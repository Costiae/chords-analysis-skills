#!/usr/bin/env python3
"""Export processed transcription note events as an editable score draft."""

import argparse
from bisect import bisect_right
from collections import defaultdict
from fractions import Fraction
from functools import lru_cache
from itertools import groupby
import json
import math
import os
from pathlib import Path
from shutil import copyfile
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

from drums import DRUM_PART_NAME, DRUM_STEM, shape_cymbal_midi
from i18n import add_language_argument, translator
from mix_balance import (BALANCE_SUFFIX, aligned_audio, apply_track_volumes,
                         estimate_mix_balance, gain_overrides, read_track_volumes)
from motif_rhythm import refine_motif_releases
from performance_midi import (PERFORMANCE_SUFFIX, check_score_midi, piano_damper_events, read_performance_notes,
                              read_piano_pedal, reuse_notation_tempos, write_note_midi, write_performance_edits)
from rhythm_snap import (RHYTHM_STRUCT_SUFFIX, acoustic_attacks, connect_upper_attacks,
                         refine_pedal_releases, review_recording)
from score_context import add_harmony_context, add_key_context, key_positions, notation_key, write_score_xml
from score_grid import Grid, NOTE_TICKS, PIANO_HAND_SPLIT, insert_tied_duration, playback_tempos, tempo_marks


TRANSCRIPTION_SUFFIX = ".transcription.json"
MAX_VOICES = 4  # MuseScore's limit per staff
DAMPER_TICKS = 240  # subdivisions of a quarter shared by our MusicXML and MIDI
STEM_LABELS = {
    "vocals": "Demucs vocal candidate",
    "bass": "Demucs bass candidate",
    "guitar": "Guitar candidate",
    "piano": "Piano candidate",
    "other": "Demucs other candidate",
    "mix": "Full mix",
    DRUM_STEM: DRUM_PART_NAME,
}
PIANO_STAVES = ("piano-upper", "piano-lower")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_piano_midi(path):
    from pretty_midi import PrettyMIDI

    tracks = [part for part in PrettyMIDI(str(path)).instruments if part.notes]
    if len(tracks) != 1 or tracks[0].is_drum or not 0 <= tracks[0].program <= 7:
        raise ValueError("Expected one piano MIDI instrument")
    return {"schema": "transcription-v1", "layout": "piano",
            "damper": piano_damper_events(tracks[0], "piano", 0), "notes": [
        {"start": n.start, "end": n.end, "midi": n.pitch,
         "stem": PIANO_STAVES[0 if n.pitch >= PIANO_HAND_SPLIT else 1]}
        for n in tracks[0].notes
    ]}


def time_grid(structure, end, fallback_bpm, fallback_meter, *, engrave_pickup=True):
    beats = [float(t) for t in structure.get("beats") or []]
    intervals = [b - a for a, b in zip(beats, beats[1:]) if b > a]
    bpm = float(structure.get("bpm") or (60 / median(intervals) if intervals else fallback_bpm))
    meter = int(structure.get("meter") or fallback_meter)
    if not math.isfinite(bpm) or bpm <= 0 or meter <= 0:
        raise ValueError("Tempo and meter must be positive")
    downbeats = [float(t) for t in structure.get("downbeats") or [] if t is not None]
    if (any(not math.isfinite(t) or t < 0 for t in downbeats)
            or any(b <= a for a, b in zip(downbeats, downbeats[1:]))):
        raise ValueError("Downbeats must be nonnegative and strictly increasing")
    changes = structure.get("meter_map") or []
    first = changes[0] if changes else {"numerator": meter, "denominator": 4}
    bar = first["numerator"] * 4 / first["denominator"] * 60 / bpm
    pickup = structure.get("pickup") if engrave_pickup else None
    reviewed_triplet_beats = (structure.get("reviewed_triplet_beats") or ()) if engrave_pickup else ()
    if pickup and not downbeats:
        raise ValueError("A pickup requires the first complete measure's downbeat")
    if not downbeats:
        downbeats = [0, bar]
    elif len(downbeats) == 1:
        downbeats.append(downbeats[0] + bar)
    if pickup:
        start = float(pickup["start"])
        if not 0 <= start < downbeats[0]:
            raise ValueError("Pickup start must be between recording time zero and the first downbeat")
        return Grid([start, *downbeats], meter, end, bpm=bpm, meter_map=changes,
                    beats=beats, leading_bars=1, pickup=pickup, reviewed_triplet_beats=reviewed_triplet_beats)
    # Keep events before the first detected downbeat on the same bar grid.
    intro_bar = downbeats[1] - downbeats[0]
    first = downbeats[0]
    leading = math.ceil(first / intro_bar - 1e-9)
    downbeats = [first - i * intro_bar for i in range(leading, 0, -1)] + downbeats
    return Grid(downbeats, meter, end, bpm=bpm, meter_map=changes,
                beats=beats, leading_bars=leading, reviewed_triplet_beats=reviewed_triplet_beats)


def assign_voices(events):
    """Combine equal-duration notes and route independent rhythms to voices."""
    voices = []
    for (start, end), pitches in sorted(events.items()):
        for voice in voices:
            if voice[-1][1] <= start:
                voice.append((start, end, pitches))
                break
        else:
            voices.append([(start, end, pitches)])
    return voices


def separate_drum_retriggers(events, spans, grid):
    """Use a finer local subdivision where two drum attacks round onto the same slot."""
    by_pitch = defaultdict(list)
    for index, event in enumerate(events):
        by_pitch[event["midi"]].append(index)
    for indexes in by_pitch.values():
        groups = [(start, list(group)) for start, group in groupby(indexes, key=lambda i: spans[i][0])]
        previous = grid.positions[0] - 1
        for i, (start, group) in enumerate(groups):
            following = groups[i + 1][0] if i + 1 < len(groups) else None
            if len(group) == 1:
                previous = start
                continue
            for division in (8, 16, 24, NOTE_TICKS):
                onsets = [max(grid.positions[0], Fraction(round(grid.time_to_pos(events[j]["start"]) * division),
                                                          division)) for j in group]
                if (onsets[0] <= previous or (following is not None and onsets[-1] >= following)
                        or any(right <= left for left, right in zip(onsets, onsets[1:]))):
                    continue
                for j, onset in zip(group, onsets):
                    spans[j] = onset, max(onset + Fraction(1, division), spans[j][1])
                break
            previous = spans[group[-1]][0]


def quantized_stem_notes(events, grid, triplets, preserve_drum_retriggers=False):
    """Resolve same-pitch collisions created by snapping before routing voices."""
    events = sorted(events, key=lambda note: note["start"])
    spans = [grid.note_span(event["start"], event["end"], triplets) for event in events]
    if any(span is None for span in spans):
        raise ValueError("The score starts after a transcribed note")
    if preserve_drum_retriggers:
        separate_drum_retriggers(events, spans, grid)
    pitches = defaultdict(list)
    for event, (start, end) in zip(events, spans):
        lane = pitches[event["midi"]]
        if lane:
            previous = lane[-1]
            if previous["start"] == start:
                previous["end"] = max(previous["end"], end)
                previous["velocity"] = max(previous["velocity"], event.get("velocity", 0.7))
                continue
            previous["end"] = min(previous["end"], start)
        lane.append({**event, "start": start, "end": end, "velocity": event.get("velocity", 0.7)})
    return [note for lane in pitches.values() for note in lane]


def drum_engraving_durations(notes, grid):
    """Engrave one chord per strike position, leaving space before the next strike."""
    chords = [(start, list(group)) for start, group in groupby(
        sorted(notes, key=lambda event: event["start"]), key=lambda event: event["start"])]
    figures = tuple(Fraction(1, n) for n in (3, 4, 6, 8, 12, 16, 24, NOTE_TICKS))
    for i, (onset, chord) in enumerate(chords):
        grid.ensure_position(onset + figures[-1])
        limit = min(max(event["end"] for event in chord), grid.positions[grid.bar_of(onset) + 1],
                    math.floor(onset) + 1)
        if i + 1 < len(chords):
            limit = min(limit, chords[i + 1][0])
        duration = next(figure for figure in figures if figure <= limit - onset)
        for event in chord:
            event["end"] = onset + duration
    return notes


def split_into_bars(events, edges):
    bars = defaultdict(list)
    for start, end, pitches in events:
        first = bisect_right(edges, start) - 1
        last = bisect_right(edges, end - 1) - 1
        for bar in range(first, last + 1):
            bars[bar].append((start, end, pitches))
    return bars


def fill_voice(voice, events, bar_start, bar_end, hide_rests, triplet_offsets=()):
    from music21 import chord, note, tie

    boundaries = {bar_start, bar_end}
    for start, end, _ in events:
        boundaries.update((max(bar_start, start), min(bar_end, end)))
    cuts = sorted(boundaries)
    for left, right in zip(cuts, cuts[1:]):
        heads = []
        for start, end, pitches in events:
            if start <= left and right <= end:
                for name in pitches:
                    head = note.Note(name)
                    if start < left:
                        head.tie = tie.Tie("continue" if right < end else "stop")
                    elif right < end:
                        head.tie = tie.Tie("start")
                    heads.append(head)
        if heads:
            heads.sort(key=lambda head: head.pitch.ps)
            item = heads[0] if len(heads) == 1 else chord.Chord(heads)
        else:
            item = note.Rest()
            item.style.hideObjectOnPrint = hide_rests
        item.quarterLength = Fraction(right - left, NOTE_TICKS)
        insert_tied_duration(voice, Fraction(left - bar_start, NOTE_TICKS), item,
                             triplet_offsets=triplet_offsets)


def separate_sustains(lanes, bar_start, bar_end, triplet_offsets):
    """Move a sustained group to an independent stem if it saves noteheads."""
    from music21 import stream

    first, second = lanes if len(lanes) == 2 else (lanes[0], [])

    def noteheads(voice_events):
        voice = stream.Voice()
        fill_voice(voice, voice_events, bar_start, bar_end, False, triplet_offsets)
        return sum(len(event.pitches) for event in voice.notes)

    best = None
    original = None
    for source, target, reverse in ((first, second, False), (second, first, True)):
        for event in sorted(source):
            start, end, _ = event
            if not (bar_start <= start and end <= bar_end and end - start >= NOTE_TICKS):
                continue
            if not any(start < boundary < end for left, right, _ in source for boundary in (left, right)):
                continue
            overlaps = [other for other in target if other[0] < end and start < other[1]]
            if any(left < bar_start or right > bar_end for left, right, _ in overlaps):
                continue
            moving = [other for other in source if other != event] + overlaps
            sustained = [other for other in target if other not in overlaps] + [event]
            if original is None:
                original = noteheads(first) + noteheads(second)
            cost = noteheads(moving) + noteheads(sustained)
            if original - cost >= 2 and (best is None or cost < best[0]):
                best = cost, (sustained, moving) if reverse else (moving, sustained)
    return None if best is None else best[1]


@lru_cache(maxsize=32)
def key_spellings(label):
    return {p.pitchClass: p.name for p in notation_key(label).pitches}


def pitch_name(midi, label):
    from music21.pitch import Pitch

    default = Pitch(midi)
    spelling = key_spellings(label).get(default.pitchClass) if label else None
    if spelling and spelling != default.name:
        spelled = Pitch(f"{spelling}4")
        spelled.octave += (midi - int(spelled.ps)) // 12
        if 0 <= spelled.octave <= 9:
            return spelled.nameWithOctave
    # An integer Pitch carries an explicit natural; a named natural starts implicit.
    return default.nameWithOctave


def mark_accidentals(part):
    """Apply the signature and each measure's alterations in onset order."""
    from music21 import chord, key, note, pitch, stream

    signature = {}
    for measure in part.getElementsByClass(stream.Measure):
        active = {}
        for _, elements in groupby(measure.flatten(), key=lambda element: element.offset):
            attacks = defaultdict(list)
            for element in elements:
                if isinstance(element, key.KeySignature):
                    changed = {p.step: p.accidental.alter for p in element.alteredPitches}
                    if changed != signature:
                        signature = changed
                        active.clear()
                elif isinstance(element, (note.Note, chord.Chord)):
                    for head in element.notes if element.isChord else (element,):
                        p = head.pitch
                        if head.tie and head.tie.type in ("continue", "stop"):
                            if p.accidental is not None:
                                p.accidental.displayStatus = False
                        else:
                            attacks[p.step, p.octave].append(p)
            for position, pitches in attacks.items():
                previous = active.get(position, signature.get(position[0], 0))
                alterations = {p.accidental.alter if p.accidental else 0 for p in pitches}
                conflicting = len(alterations) > 1
                for p in pitches:
                    alteration = p.accidental.alter if p.accidental else 0
                    show = conflicting or alteration != previous
                    if show and p.accidental is None:
                        p.accidental = pitch.Accidental("natural")
                    if p.accidental is not None:
                        p.accidental.displayStatus = show
                active[position] = None if conflicting else next(iter(alterations))
    part.streamStatus.accidentals = True


def build_score(document, structure, title, fallback_bpm=120, fallback_meter=4, timing=None,
                analysis=None, materials=None, *, lang=None, independent_sustains=False):
    from music21 import clef, instrument, layout, metadata, meter, pitch, stream

    if document.get("schema") != "transcription-v1":
        raise ValueError("Expected a transcription-v1 document")
    notes = document.get("notes") or []
    if not notes:
        raise ValueError("Transcription contains no processed note events")
    for event in notes:
        start, end, midi = event["start"], event["end"], event["midi"]
        if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end
                and type(midi) is int):
            raise ValueError(f"Invalid processed note event: {event}")
        if not 12 <= midi <= 127:  # MusicXML pitch octaves start at C0.
            raise ValueError(f"MIDI pitch {midi} is outside the supported MusicXML range (12–127)")
    piano = document.get("layout") == "piano"
    damper = (document.get("damper") or ()) if piano else ()
    end = max(max(event["end"] for event in notes),
              max((event["time"] for event in damper), default=0))
    grid = time_grid(structure, end, fallback_bpm, fallback_meter)
    notes_by_stem = defaultdict(list)
    for event in notes:
        notes_by_stem[event["stem"]].append(event)
    triplets = {stem: grid.triplet_beats(events) for stem, events in notes_by_stem.items()}
    score_notes = []
    for stem, events in notes_by_stem.items():
        use_kit = stem == DRUM_STEM
        taken = quantized_stem_notes(events, grid, triplets[stem], preserve_drum_retriggers=use_kit)
        score_notes.extend(drum_engraving_durations(taken, grid) if use_kit else taken)
    last_tick = max(int(event["end"] * NOTE_TICKS) for event in score_notes)
    # Locate continuous controls more precisely than note subdivisions. Both
    # the MusicXML exporter and the MIDI writer can represent 1/240 exactly.
    score_damper = []
    for event in sorted(damper, key=lambda event: event["time"]):
        pos = grid.time_to_pos(max(event["time"], grid.start))
        time = Fraction(round(pos * DAMPER_TICKS), DAMPER_TICKS)
        score_damper.append({**event, "time": time})
    end_q = max(Fraction(last_tick, NOTE_TICKS), max((event["time"] for event in score_damper), default=0))
    tr = translator(lang)
    caption = (tr("Recording Transcription Draft", "原音转写草稿") if notes_by_stem.keys() == {"mix"}
               else tr("Stem Candidate Draft", "模型分轨候选草稿"))
    if piano:
        caption = tr("Piano Transcription Draft", "钢琴转写草稿")
    score = stream.Score()
    score.metadata = metadata.Metadata(title=f"{title} ({caption})")
    score.metadata.addContributor(metadata.Contributor(name="chords-analysis", role="transcriber"))
    # A short note may round to the final barline and need one extra bar.
    grid.ensure_position(end_q)
    edges = [round(p * NOTE_TICKS) for p in grid.positions]
    bar_count = bisect_right(grid.positions, end_q - Fraction(1, DAMPER_TICKS))
    if score_damper and score_damper[-1]["value"] != 0:
        score_damper.append({**score_damper[-1], "value": 0, "time": grid.positions[bar_count]})
    if timing is not None:
        timing.update(audio_map=grid.recording_timeline(bar_count), grid=grid,
                      score_bars=bar_count, score_notes=score_notes, score_damper=score_damper)
    marks = tempo_marks(grid, bar_count)
    keys = key_positions(analysis or {}, grid, bar_count)
    key_offsets = [position for position, _ in keys]
    tracks = defaultdict(lambda: defaultdict(set))
    keyboard_staves = piano or ("piano" in notes_by_stem and len(notes_by_stem) > 1)
    for event in score_notes:
        onset, release, midi = event["start"], event["end"], event["midi"]
        staff = event["stem"]
        if piano or (keyboard_staves and staff == "piano"):
            staff = PIANO_STAVES[0 if midi >= PIANO_HAND_SPLIT else 1]
        key_index = bisect_right(key_offsets, onset) - 1
        name = pitch_name(midi, keys[key_index][1] if key_index >= 0 and staff != DRUM_STEM else None)
        tracks[staff][int(onset * NOTE_TICKS), int(release * NOTE_TICKS)].add(name)

    first_part = True
    if piano:
        stem_order = PIANO_STAVES
    else:
        ordered = ("vocals", "guitar", *(PIANO_STAVES if keyboard_staves else ("piano",)),
                   "bass", DRUM_STEM, "other")
        stem_order = (*ordered, *sorted(tracks.keys() - set(ordered)))
    single_track_triplets = next(iter(triplets.values()))
    keyboard_parts = []
    for stem in stem_order:
        keyboard = keyboard_staves and stem in PIANO_STAVES
        if not keyboard and stem not in tracks:
            continue
        staff_triplets = triplets.get("piano" if keyboard else stem, single_track_triplets)
        if piano or stem == DRUM_STEM:
            # Give each hand or drum kit one rhythmic voice with per-note ties.
            lanes = [[(start, end, pitches) for (start, end), pitches in tracks[stem].items()]]
        else:
            lanes = assign_voices(tracks[stem])
            limit = 2 if keyboard or stem == "guitar" else MAX_VOICES
            if (keyboard or stem in ("guitar", "other")) and len(lanes) > limit:
                # Keep each instrument on its staff. Ties in the last voice
                # retain every sounding pitch and its own release.
                overflow = [event for lane in lanes[limit - 1:] for event in lane]
                lanes[limit - 1:] = [overflow]
            if not lanes:
                lanes = [[]]
        voices = [split_into_bars(lane, edges) for lane in lanes]
        for index in range(0, len(voices), MAX_VOICES):
            part = (stream.PartStaff if keyboard else stream.Part)(id=f"{stem}-{index // MAX_VOICES + 1}")
            part.partName = "Piano" if keyboard else STEM_LABELS.get(stem, stem)
            if keyboard:
                if not keyboard_parts:
                    part.insert(0, instrument.Piano())
                keyboard_parts.append(part)
            if index:
                part.partName += f" ({index // MAX_VOICES + 1})"
            staff_voices = voices[index:index + MAX_VOICES]
            measures = []
            for bar in range(bar_count):
                measure = stream.Measure(number=bar if grid.pickup_padding else bar + 1)
                if bar == 0:
                    measure.paddingLeft = grid.pickup_padding
                    clefs = {DRUM_STEM: clef.PercussionClef, "bass": clef.BassClef, "piano-lower": clef.BassClef}
                    measure.insert(0, clefs.get(stem, clef.TrebleClef)())
                if not bar or grid.signatures[bar] != grid.signatures[bar - 1]:
                    n, d = grid.signatures[bar]
                    measure.insert(0, meter.TimeSignature(f"{n}/{d}"))
                if first_part:
                    for offset, mark in marks[bar]:
                        measure.insert(offset, mark)
                start, end = edges[bar:bar + 2]
                beat_triplets = grid.triplets_in_bar(bar, staff_triplets)
                bar_lanes = [bars.get(bar, []) for bars in staff_voices]
                split = None
                if independent_sustains and (keyboard or stem in ("guitar", "piano")):
                    split = separate_sustains(bar_lanes, start, end, beat_triplets)
                directions = ()
                if split:
                    bar_lanes = split
                    # Use the rendered registers to distinguish the two rhythms on the staff.
                    registers = [median(pitch.Pitch(name).ps for _, _, heads in lane for name in heads)
                                 for lane in bar_lanes]
                    directions = ("up", "down") if registers[0] >= registers[1] else ("down", "up")
                for voice_num, events in enumerate(bar_lanes, start=1):
                    if voice_num > 1 and not events:
                        continue
                    voice = measure
                    if len(bar_lanes) > 1:
                        voice = stream.Voice(id=voice_num)
                        measure.insert(0, voice)
                    fill_voice(voice, events, start, end, hide_rests=voice_num > 1,
                               triplet_offsets=beat_triplets)
                    if split:
                        for item in voice.notes:
                            item.stemDirection = directions[voice_num - 1]
                        if voice_num == 1:
                            for rest in voice.getElementsByClass("Rest"):
                                onset = start + round(rest.offset * NOTE_TICKS)
                                release = onset + round(rest.quarterLength * NOTE_TICKS)
                                if any(left <= onset and release <= right for left, right, _ in bar_lanes[1]):
                                    rest.style.hideObjectOnPrint = True
                part.insert(grid.positions[bar] - grid.pickup_padding, measure)
                measures.append(measure)
            if stem != DRUM_STEM:
                add_key_context(measures, grid, keys, show_text=first_part)
                mark_accidentals(part)
                if first_part and analysis:
                    add_harmony_context(measures, grid, analysis, materials)
            score.insert(0, part)
            first_part = False
    if len(keyboard_parts) > 1:
        score.insert(0, layout.StaffGroup(keyboard_parts, name="Piano", symbol="brace", barTogether=True))
    return score


def write_project(musicxml, destination, executable=None, overwrite=False):
    from band_score import musescore_binary

    if destination.exists() and not overwrite:
        print(f"Kept existing MuseScore project: {destination}")
        return
    with TemporaryDirectory(dir=destination.parent) as tempdir:
        project = Path(tempdir) / destination.name
        result = subprocess.run(
            [str(musescore_binary(executable)), "-o", str(project), str(musicxml)],
            capture_output=True, text=True, timeout=240,
        )
        if result.returncode or not zipfile.is_zipfile(project):
            raise ValueError(f"MuseScore conversion failed: {result.stderr.strip() or result.stdout.strip()}")
        with zipfile.ZipFile(project) as archive:
            if not any(name.endswith(".mscx") for name in archive.namelist()):
                raise ValueError("MuseScore project archive has no score")
        if overwrite:
            project.replace(destination)
        else:
            try:
                os.link(project, destination)
            except FileExistsError:
                print(f"Kept existing MuseScore project: {destination}")
                return
    print(destination)


def track_gain_option(value):
    try:
        name, raw = value.split("=", 1)
        db = float(raw)
        if name.strip() and math.isfinite(db):
            return name.strip(), db
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Expected TRACK=DB with a finite gain")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="A .transcription.json file or a piano performance MIDI")
    parser.add_argument("--piano-midi", action="store_true", help="Engrave one named piano MIDI on two register-based staves")
    parser.add_argument("--piano-layout", action="store_true", help="Engrave one transcribed piano track on a grand staff")
    parser.add_argument("--outdir", type=Path, help="Defaults to the input directory")
    parser.add_argument("--struct", type=Path, help="Defaults to the matching .struct.json, if available")
    parser.add_argument("--audio", type=Path, help="Original recording for the score player")
    parser.add_argument("--performance-midi", type=Path, help="Use reviewed MIDI on the same recording time axis")
    parser.add_argument("--release-reference", type=Path, action="append",
                        help="Use independent transcription JSON to refine releases in --performance-midi (repeatable)")
    parser.add_argument("--review-motifs", action="store_true",
                        help="Check repeated motifs against the recording and refine --performance-midi onsets")
    parser.add_argument("--connect-upper-attacks", action="store_true",
                        help="Write right-hand MIDI key releases at the next engraved attack")
    parser.add_argument("--no-rhythm-snap", action="store_true", help="Keep detected times when creating the source MIDI")
    parser.add_argument("--independent-sustains", action="store_true",
                        help="Reduce unnecessary ties on piano and guitar with independent stems")
    parser.add_argument("--reuse-notation-midi", type=Path,
                        help="Retain a previous notation MIDI and its tempo map for a layout-only export")
    parser.add_argument("--balance-stems", action="store_true", help="Set MIDI track volumes from aligned audio stems")
    parser.add_argument("--track-gain", type=track_gain_option, action="append", default=[], metavar="TRACK=DB",
                        help="Trim one MIDI track relative to its current level, e.g. bass=-7 (repeatable)")
    parser.add_argument("--shape-cymbals", action="store_true",
                        help="Recalculate generic cymbal MIDI velocities from the drum stem")
    parser.add_argument("--hybrid-vocals", action="store_true",
                        help="Add playback with the separated original vocal and MIDI accompaniment")
    parser.add_argument("--bpm", type=float, default=120, help="Fallback quarter-note BPM (120)")
    parser.add_argument("--meter", type=int, default=4, help="Fallback beats per bar (4, quarter-note beat)")
    parser.add_argument("--mscz", action="store_true", help="Also export a native MuseScore project")
    parser.add_argument("--no-pdf", action="store_true", help="Skip the PDF preview")
    parser.add_argument("--musescore-bin", help="MuseScore executable for PDF and MSCZ")
    parser.add_argument("--overwrite-project", action="store_true", help="Replace an existing MSCZ")
    add_language_argument(parser)
    args = parser.parse_args()
    tr = translator(args.lang)
    if args.overwrite_project and not args.mscz:
        parser.error("--overwrite-project requires --mscz")
    if args.release_reference and (not args.performance_midi or args.piano_midi):
        parser.error("--release-reference requires --performance-midi and a transcription JSON input")
    if args.review_motifs and (not args.performance_midi or args.no_rhythm_snap):
        parser.error("--review-motifs requires --performance-midi with rhythm review enabled")
    if args.connect_upper_attacks and (not args.piano_layout or args.piano_midi):
        parser.error("--connect-upper-attacks requires --piano-layout with a transcription JSON input")
    if args.piano_midi:
        if args.input.suffix.lower() not in (".mid", ".midi"):
            parser.error("--piano-midi expects a MIDI file")
        name = args.input.stem.removesuffix(".piano")
        document = load_piano_midi(args.input)
    else:
        if not args.input.name.endswith(TRANSCRIPTION_SUFFIX):
            parser.error("input must end in .transcription.json")
        name = args.input.name.removesuffix(TRANSCRIPTION_SUFFIX)
        document = load_json(args.input)
    structure_path = args.struct or args.input.with_name(f"{name}.struct.json")
    structure = load_json(structure_path) if args.struct or structure_path.is_file() else {}
    source, timing_source = document.get("source_sha256"), structure.get("source_sha256")
    if source and timing_source and source != timing_source:
        message = f"Structure belongs to a different recording: {structure_path}"
        if args.struct:
            raise ValueError(message)
        print(f"{message}; using fallback tempo and meter", file=sys.stderr)
        structure = {}

    chords_path = args.input.with_name(f"{name}.chords.json")
    analysis = load_json(chords_path) if chords_path.is_file() else {}
    song = analysis.get("song") or {}
    if source and song.get("source_sha256") != source:
        analysis, song = {}, {}
    materials_path = args.input.with_name(f"{name}.materials.json")
    materials = load_json(materials_path) if analysis and materials_path.is_file() else {}
    outdir = args.outdir or args.input.parent
    outdir.mkdir(parents=True, exist_ok=True)
    original = args.audio
    if original is None and source and song.get("source_file"):
        match = Path(song["source_file"])
        if match.is_file():
            original = match
    performance = args.performance_midi
    performance_start = None
    if args.piano_midi and performance is not None:
        parser.error("--performance-midi expects a transcription JSON input")
    if args.piano_midi and (args.shape_cymbals or args.hybrid_vocals):
        parser.error("Stem playback options require a multitrack transcription JSON")
    gains = dict(args.track_gain)
    if len(gains) != len(args.track_gain):
        parser.error("--track-gain can specify each track once")
    if args.piano_midi and gains:
        parser.error("--track-gain requires a transcription JSON")
    reference_audio = aligned_audio(document, args.input.parent) if args.shape_cymbals or args.hybrid_vocals else {}
    if args.shape_cymbals and DRUM_STEM not in reference_audio:
        parser.error("--shape-cymbals needs the matching drum WAV in the separation manifest")
    if args.hybrid_vocals and "vocals" not in reference_audio:
        parser.error("--hybrid-vocals needs the matching vocal WAV in the separation manifest")
    suffix = "piano" if args.piano_midi else "transcribed"
    musicxml = outdir / f"{name}.{suffix}.musicxml"
    midi = musicxml.with_suffix(".mid")
    # Keep the original performance MIDI available with its raw timing and pedals.
    if args.piano_midi:
        midi = outdir / f"{name}.piano.score.mid"
    with TemporaryDirectory(dir=outdir) as tempdir:
        work = Path(tempdir)
        staged_performance = None
        staged_structure = None
        mix_report = {}
        track_volumes = {}
        edits = []
        if not args.piano_midi:
            notes = document.get("notes") or []
            if not notes:
                raise ValueError("Transcription contains no processed note events")
            duration = max(song.get("duration_sec") or 0, max(note["end"] for note in notes))
            grid = time_grid(structure, duration, args.bpm, args.meter, engrave_pickup=False)
            performance_start = grid.start
            if args.release_reference:
                from separation import source_id

                references = [load_json(path) for path in args.release_reference]
                recording_ids = {digest for digest in
                                 (source, timing_source, *(ref.get("source_sha256") for ref in references))
                                 if digest}
                if len(recording_ids) > 1 or original is None or (
                        recording_ids and source_id(original) not in recording_ids):
                    raise ValueError("The release reference, structure and audio must describe the same recording")
                reviewed = read_performance_notes(performance, document, performance_start)
                stems = {note["stem"] for note in reviewed["notes"]}
                if len(stems) != 1:
                    raise ValueError("Pedal release refinement expects one piano track")
                pedals = read_piano_pedal(performance, next(iter(stems)), performance_start)
                measured = time_grid(structure, duration, args.bpm, args.meter)
                if pedals and (structure.get("downbeats") or []):
                    attacks = acoustic_attacks(original)
                    source_notes = reviewed["notes"]
                    per_reference = [
                        {(edit["stem"], edit["midi"], edit["note_start"], edit["to"]): edit
                         for edit in refine_pedal_releases(source_notes, measured, attacks, pedals, ref["notes"])}
                        for ref in references
                    ]
                    edits = [edit for key, edit in per_reference[0].items()
                             if all(key in others for others in per_reference[1:])]
                    if args.review_motifs:
                        motif_edits = refine_motif_releases(source_notes, measured, attacks, pedals, references)
                        motif_notes = {(edit["stem"], edit["midi"], edit["note_start"]) for edit in motif_edits}
                        edits = [edit for edit in edits
                                 if (edit["stem"], edit["midi"], edit["note_start"]) not in motif_notes]
                        edits.extend(motif_edits)
                output_performance = outdir / f"{name}{PERFORMANCE_SUFFIX}"
                staged_performance = work / output_performance.name
                write_performance_edits(performance, staged_performance, edits, performance_start)
                performance = output_performance
                previous_release = structure.get("release_refinement") or {}
                engines = list(dict.fromkeys(
                    [*previous_release.get("reference_engines", [previous_release.get("reference_engine")]),
                     *(ref.get("engine") for ref in references)]))
                structure = {**structure, "release_refinement": {
                    "reference_engine": references[0].get("engine"),
                    "reference_engines": [name for name in engines if name],
                    "changes": previous_release.get("changes", []) + edits}}
            elif performance is None:
                pedals = document.get("pedals") or ()
                pitched = [event for event in notes if event["stem"] != DRUM_STEM]
                if not args.no_rhythm_snap and pitched:
                    measured = time_grid(structure, duration, args.bpm, args.meter)
                    updated, structure = review_recording(pitched, structure, measured, original,
                                                          source or timing_source, pedals)
                    notes = sorted([*updated, *(event for event in notes if event["stem"] == DRUM_STEM)],
                                   key=lambda event: event["start"])
                else:
                    structure = {**structure, "rhythm_snap": {"status": "disabled", "changes": []}}
                performance = outdir / f"{name}{PERFORMANCE_SUFFIX}"
                staged_performance = work / performance.name
                write_note_midi(staged_performance, notes, grid, analysis, pedals=pedals)
                edits = structure["rhythm_snap"]["changes"]
            if args.review_motifs:
                midi_source = staged_performance or performance
                reviewed = read_performance_notes(midi_source, document, performance_start)
                measured = time_grid(structure, duration, args.bpm, args.meter)
                previous = structure.get("rhythm_snap", {}).get("changes", [])
                _, structure = review_recording(reviewed["notes"], structure, measured, original,
                                                source or timing_source, motifs_only=True)
                report = structure["rhythm_snap"]
                if report["status"] == "skipped":
                    raise ValueError(f"Motif review skipped: {report['reason']}")
                onset_edits = report["changes"]
                report["changes"] = previous + onset_edits
                edits.extend(onset_edits)
                performance = outdir / f"{name}{PERFORMANCE_SUFFIX}"
                staged_performance = work / "motif-review.mid"
                write_performance_edits(midi_source, staged_performance, onset_edits, performance_start)
            if args.connect_upper_attacks:
                midi_source = staged_performance or performance
                reviewed = read_performance_notes(midi_source, document, performance_start)
                notes = reviewed["notes"]
                if len({note["stem"] for note in notes}) != 1:
                    parser.error("--connect-upper-attacks expects a single transcribed instrument track")
                measured = time_grid(structure, max(duration, max(n["end"] for n in notes)), args.bpm, args.meter)
                releases = connect_upper_attacks(notes, measured)
                previous = (structure.get("upper_attack_connection") or {}).get("changes", [])
                structure = {**structure, "upper_attack_connection": {"changes": previous + releases}}
                edits.extend(releases)
                performance = outdir / f"{name}{PERFORMANCE_SUFFIX}"
                staged_performance = work / "connected.mid"
                write_performance_edits(midi_source, staged_performance, releases, performance_start,
                                        allow_release_extension=True)
            if args.shape_cymbals:
                shaped = work / "cymbals.mid"
                shape_cymbal_midi(staged_performance or performance, shaped, reference_audio[DRUM_STEM],
                                  performance_start)
                performance = outdir / f"{name}{PERFORMANCE_SUFFIX}"
                staged_performance = shaped
            auto_balance = args.performance_midi is None and bool(document.get("separations"))
            if args.balance_stems or auto_balance:
                playback_midi = staged_performance or performance
                try:
                    mix_report = estimate_mix_balance(playback_midi, aligned_audio(document, args.input.parent))
                except (ImportError, OSError, subprocess.SubprocessError, ValueError) as exc:
                    print(f"[WARN] Could not measure stem balance: {exc}", file=sys.stderr)
                if mix_report:
                    volumes = {stem: entry["cc7"] for stem, entry in mix_report["stems"].items()}
                    balanced = work / "balanced.mid"
                    apply_track_volumes(playback_midi, balanced, volumes)
                    performance = outdir / f"{name}{PERFORMANCE_SUFFIX}"
                    staged_performance = balanced
                elif args.balance_stems:
                    print("[WARN] Stem balance requires at least two usable aligned audio stems and FFmpeg",
                          file=sys.stderr)
            if gains:
                current = staged_performance or performance
                overrides = gain_overrides(current, gains)
                adjusted = work / "track-gain.mid"
                apply_track_volumes(current, adjusted, {stem: item["cc7"] for stem, item in overrides.items()})
                performance = outdir / f"{name}{PERFORMANCE_SUFFIX}"
                staged_performance = adjusted
                mix_report.setdefault("method", "midi-track-gain")
                entries = mix_report.setdefault("stems", {})
                for stem, item in overrides.items():
                    entries.setdefault(stem, {}).update(item)
            if staged_performance is not None:
                staged_structure = work / f"{name}{RHYTHM_STRUCT_SUFFIX}"
                staged_structure.write_text(json.dumps(structure, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")
            playback_midi = staged_performance or performance
            track_volumes = read_track_volumes(playback_midi)
            document = read_performance_notes(playback_midi, document, performance_start)
            if args.piano_layout:
                if len({note["stem"] for note in document["notes"]}) != 1:
                    parser.error("--piano-layout expects a single transcribed instrument track")
                document["layout"] = "piano"
        timing = {}
        score = build_score(document, structure, name, args.bpm, args.meter, timing=timing,
                            analysis=analysis, materials=materials, lang=args.lang,
                            independent_sustains=args.independent_sustains)
        temporary_score = work / musicxml.name
        temporary_midi = work / midi.name
        damper = timing["score_damper"]
        score_grid = timing["grid"]
        bar_count = timing["score_bars"]
        score_notes = timing["score_notes"]
        if args.piano_midi:
            score_notes = [{**note, "stem": "piano"} for note in score_notes]
        write_note_midi(temporary_midi, score_notes, timing["grid"], analysis,
                        score_bars=bar_count, damper=damper, track_volumes=track_volumes)
        padding = score_grid.pickup_padding
        if args.reuse_notation_midi is not None:
            tempos = reuse_notation_tempos(args.reuse_notation_midi, temporary_midi,
                                           padding, score_grid.positions[bar_count] - padding)
            copyfile(args.reuse_notation_midi, temporary_midi)
        else:
            tempos = playback_tempos(score_grid, bar_count)
        write_score_xml(score, temporary_score, padding,
                        damper=damper, positions=score_grid.positions[:bar_count + 1],
                        drum_kit=any(event["stem"] == DRUM_STEM for event in score_notes), tempos=tempos)
        check_score_midi(temporary_score, temporary_midi, padding)
        if staged_performance is not None:
            staged_performance.replace(performance)
            staged_structure.replace(outdir / staged_structure.name)
            print(f"{performance} ({len(edits)} rhythm edits)", flush=True)
        temporary_score.replace(musicxml)
        temporary_midi.replace(midi)
        if mix_report:
            mix_report["source_sha256"] = source
            balance = work / f"{name}{BALANCE_SUFFIX}"
            balance.write_text(json.dumps(mix_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            balance.replace(outdir / balance.name)
    print(musicxml, flush=True)
    from score_sheet import export_previews

    caption = (tr("Piano Transcription Score", "钢琴转写谱") if document.get("layout") == "piano"
               else tr("Transcription Draft", "转写草稿"))
    export_previews(musicxml, midi=midi, audio=original, audio_map=timing["audio_map"],
                    performance_midi=performance, performance_start=performance_start,
                    midi_start_q=timing["grid"].pickup_padding,
                    vocal_stem=reference_audio.get("vocals"),
                    title=f"{name} · {caption}", recording_name=name,
                    pdf=not args.no_pdf, musescore_bin=args.musescore_bin, lang=args.lang)
    if args.mscz:
        write_project(musicxml.resolve(), musicxml.with_suffix(".mscz").resolve(),
                      args.musescore_bin, args.overwrite_project)


if __name__ == "__main__":
    try:
        main()
    except (ImportError, KeyError, OSError, TypeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"Transcription score export failed: {exc}", file=sys.stderr)
        sys.exit(2)
