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
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

from i18n import add_language_argument, translator
from mix_balance import (BALANCE_SUFFIX, aligned_audio, apply_track_volumes,
                         estimate_mix_balance, read_track_volumes)
from motif_rhythm import refine_motif_releases
from performance_midi import (PERFORMANCE_SUFFIX, check_score_midi, piano_damper_events, read_performance_notes,
                              read_piano_pedal, write_note_midi, write_performance_edits)
from rhythm_snap import (RHYTHM_STRUCT_SUFFIX, acoustic_attacks, connect_upper_attacks,
                         refine_pedal_releases, review_recording)
from score_context import add_harmony_context, add_key_context, key_positions, notation_key, write_score_xml
from score_grid import Grid, NOTE_TICKS, PIANO_HAND_SPLIT, insert_tied_duration, tempo_marks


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


def quantized_stem_notes(events, grid, triplets):
    """Resolve same-pitch collisions created by snapping before routing voices."""
    pitches = defaultdict(list)
    for event in sorted(events, key=lambda note: note["start"]):
        span = grid.note_span(event["start"], event["end"], triplets)
        if span is None:
            raise ValueError("The score starts after a transcribed note")
        start, end = span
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
                analysis=None, materials=None, *, lang=None):
    from music21 import clef, instrument, layout, metadata, meter, stream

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
    score_notes = [event for stem, events in notes_by_stem.items()
                   for event in quantized_stem_notes(events, grid, triplets[stem])]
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
    for event in score_notes:
        onset, release, midi = event["start"], event["end"], event["midi"]
        staff = PIANO_STAVES[0 if midi >= PIANO_HAND_SPLIT else 1] if piano else event["stem"]
        key_index = bisect_right(key_offsets, onset) - 1
        name = pitch_name(midi, keys[key_index][1] if key_index >= 0 else None)
        tracks[staff][int(onset * NOTE_TICKS), int(release * NOTE_TICKS)].add(name)

    first_part = True
    stem_order = PIANO_STAVES if piano else (*STEM_LABELS, *sorted(tracks.keys() - STEM_LABELS.keys()))
    single_track_triplets = next(iter(triplets.values()))
    for stem in stem_order:
        if not piano and stem not in tracks:
            continue
        staff_triplets = triplets.get(stem, single_track_triplets)
        if piano:
            # One rhythmic voice per hand. Each sounding note keeps its own tie chain.
            lanes = [[(start, end, pitches) for (start, end), pitches in tracks[stem].items()]]
        else:
            lanes = assign_voices(tracks[stem])
        voices = [split_into_bars(lane, edges) for lane in lanes]
        for index in range(0, len(voices), MAX_VOICES):
            part = (stream.PartStaff if piano else stream.Part)(id=f"{stem}-{index // MAX_VOICES + 1}")
            part.partName = "Piano" if piano else STEM_LABELS.get(stem, stem)
            if piano and first_part:
                part.insert(0, instrument.Piano())
            if index:
                part.partName += f" ({index // MAX_VOICES + 1})"
            staff_voices = voices[index:index + MAX_VOICES]
            measures = []
            for bar in range(bar_count):
                measure = stream.Measure(number=bar if grid.pickup_padding else bar + 1)
                if bar == 0:
                    measure.paddingLeft = grid.pickup_padding
                    measure.insert(0, clef.BassClef() if stem in ("bass", "piano-lower") else clef.TrebleClef())
                if not bar or grid.signatures[bar] != grid.signatures[bar - 1]:
                    n, d = grid.signatures[bar]
                    measure.insert(0, meter.TimeSignature(f"{n}/{d}"))
                if first_part:
                    for offset, mark in marks[bar]:
                        measure.insert(offset, mark)
                for voice_num, bars in enumerate(staff_voices, start=1):
                    events = bars.get(bar, [])
                    if voice_num > 1 and not events:
                        continue
                    voice = measure
                    if len(staff_voices) > 1:
                        voice = stream.Voice(id=voice_num)
                        measure.insert(0, voice)
                    fill_voice(voice, events, edges[bar], edges[bar + 1], hide_rests=voice_num > 1,
                               triplet_offsets=grid.triplets_in_bar(bar, staff_triplets))
                part.insert(grid.positions[bar] - grid.pickup_padding, measure)
                measures.append(measure)
            add_key_context(measures, grid, keys, show_text=first_part)
            mark_accidentals(part)
            if first_part and analysis:
                add_harmony_context(measures, grid, analysis, materials)
            score.insert(0, part)
            first_part = False
    if piano and len(score.parts) > 1:
        score.insert(0, layout.StaffGroup(score.parts, name="Piano", symbol="brace", barTogether=True))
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
    parser.add_argument("--balance-stems", action="store_true", help="Set MIDI track volumes from aligned audio stems")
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
                if not args.no_rhythm_snap:
                    measured = time_grid(structure, duration, args.bpm, args.meter)
                    notes, structure = review_recording(notes, structure, measured, original,
                                                        source or timing_source, pedals)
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
                            analysis=analysis, materials=materials, lang=args.lang)
        temporary_score = work / musicxml.name
        temporary_midi = work / midi.name
        damper = timing["score_damper"]
        score_grid = timing["grid"]
        bar_count = timing["score_bars"]
        write_score_xml(score, temporary_score, score_grid.pickup_padding,
                        damper=damper, positions=score_grid.positions[:bar_count + 1])
        score_notes = timing["score_notes"]
        if args.piano_midi:
            score_notes = [{**note, "stem": "piano"} for note in score_notes]
        write_note_midi(temporary_midi, score_notes, timing["grid"], analysis,
                        score_bars=bar_count, damper=damper, track_volumes=track_volumes)
        check_score_midi(temporary_score, temporary_midi, timing["grid"].pickup_padding)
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
