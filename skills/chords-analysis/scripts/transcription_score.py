#!/usr/bin/env python3
"""Export processed transcription note events as an editable score draft."""

import argparse
from collections import defaultdict
import json
import math
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
import zipfile

from score_grid import Grid, QUANT


TRANSCRIPTION_SUFFIX = ".transcription.json"
MAX_VOICES = 4  # MuseScore's limit per staff
STEM_LABELS = {
    "vocals": "Vocals",
    "bass": "Bass",
    "guitar": "Guitar candidate",
    "piano": "Piano candidate",
    "other": "Other pitched instruments",
    "mix": "Full mix",
}


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def time_grid(structure, end, fallback_bpm, fallback_meter):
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
    bar = meter * 60 / bpm
    if not downbeats:
        downbeats = [0, bar]
    elif len(downbeats) == 1:
        downbeats.append(downbeats[0] + bar)
    # Keep events before the first detected downbeat on the same bar grid.
    intro_bar = downbeats[1] - downbeats[0]
    first = downbeats[0]
    leading = math.ceil(first / intro_bar - 1e-9)
    downbeats = [first - i * intro_bar for i in range(leading, 0, -1)] + downbeats
    return Grid(downbeats, meter, end)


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


def split_into_bars(voice, bar_ticks):
    bars = defaultdict(list)
    for start, end, pitches in voice:
        for bar in range(start // bar_ticks, (end - 1) // bar_ticks + 1):
            bar_start = bar * bar_ticks
            left, right = max(start, bar_start), min(end, bar_start + bar_ticks)
            incoming, outgoing = left > start, right < end
            tie_type = ("continue" if outgoing else "stop") if incoming else (
                "start" if outgoing else None)
            bars[bar].append((left - bar_start, right - bar_start, pitches, tie_type))
    return bars


def fill_voice(voice, events, bar_ticks, hide_rests):
    from music21 import chord, note, tie

    cursor = 0
    for start, end, pitches, tie_type in events:
        if start > cursor:
            rest = note.Rest(quarterLength=(start - cursor) / QUANT)
            rest.style.hideObjectOnPrint = hide_rests
            voice.insert(cursor / QUANT, rest)
        heads = [note.Note(midi) for midi in sorted(pitches)]
        item = heads[0] if len(heads) == 1 else chord.Chord(heads)
        item.quarterLength = (end - start) / QUANT
        if tie_type:
            item.tie = tie.Tie(tie_type)
        voice.insert(start / QUANT, item)
        cursor = end
    if cursor < bar_ticks:
        rest = note.Rest(quarterLength=(bar_ticks - cursor) / QUANT)
        rest.style.hideObjectOnPrint = hide_rests
        voice.insert(cursor / QUANT, rest)


def build_score(document, structure, title, fallback_bpm=120, fallback_meter=4):
    from music21 import clef, metadata, meter, stream, tempo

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
    tracks = defaultdict(lambda: defaultdict(set))
    grid = time_grid(structure, max(event["end"] for event in notes), fallback_bpm, fallback_meter)
    bar_ticks = grid.meter * QUANT
    last_tick = 0
    for event in notes:
        left = round(grid.time_to_pos(event["start"]) * QUANT)
        right = max(left + 1, round(grid.time_to_pos(event["end"]) * QUANT))
        tracks[event["stem"]][left, right].add(event["midi"])
        last_tick = max(last_tick, right)

    score = stream.Score()
    score.metadata = metadata.Metadata(title=f"{title} (Transcription draft)")
    # A short note may round to the final barline and need one extra bar.
    bar_count = (last_tick + bar_ticks - 1) // bar_ticks
    first_part = True
    for stem in (*STEM_LABELS, *sorted(tracks.keys() - STEM_LABELS.keys())):
        if stem not in tracks:
            continue
        voices = [split_into_bars(voice, bar_ticks) for voice in assign_voices(tracks[stem])]
        for index in range(0, len(voices), MAX_VOICES):
            part = stream.Part(id=f"{stem}-{index // MAX_VOICES + 1}")
            part.partName = STEM_LABELS.get(stem, stem)
            if index:
                part.partName += f" ({index // MAX_VOICES + 1})"
            staff_voices = voices[index:index + MAX_VOICES]
            previous_bpm = None
            for bar in range(bar_count):
                measure = stream.Measure(number=bar + 1)
                if bar == 0:
                    measure.insert(0, meter.TimeSignature(f"{grid.meter}/4"))
                    measure.insert(0, clef.BassClef() if stem == "bass" else clef.TrebleClef())
                if first_part:
                    bpm = round(60 * grid.meter / grid.bar_len(min(bar, grid.bars - 1)), 1)
                    if bpm != previous_bpm:
                        measure.insert(0, tempo.MetronomeMark(number=bpm))
                        previous_bpm = bpm
                for voice_num, bars in enumerate(staff_voices, start=1):
                    events = bars.get(bar, [])
                    if voice_num > 1 and not events:
                        continue
                    voice = measure
                    if len(staff_voices) > 1:
                        voice = stream.Voice(id=voice_num)
                        measure.insert(0, voice)
                    fill_voice(voice, events, bar_ticks, hide_rests=voice_num > 1)
                part.insert(bar * grid.meter, measure)
            score.insert(0, part)
            first_part = False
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
    parser.add_argument("input", type=Path, help="A .transcription.json file")
    parser.add_argument("--outdir", type=Path, help="Defaults to the input directory")
    parser.add_argument("--struct", type=Path, help="Defaults to the matching .struct.json, if available")
    parser.add_argument("--bpm", type=float, default=120, help="Fallback quarter-note BPM (120)")
    parser.add_argument("--meter", type=int, default=4, help="Fallback beats per bar (4, quarter-note beat)")
    parser.add_argument("--mscz", action="store_true", help="Also export a native MuseScore project")
    parser.add_argument("--musescore-bin", help="MuseScore executable for --mscz")
    parser.add_argument("--overwrite-project", action="store_true", help="Replace an existing MSCZ")
    args = parser.parse_args()
    if (args.musescore_bin or args.overwrite_project) and not args.mscz:
        parser.error("--musescore-bin and --overwrite-project require --mscz")
    if not args.input.name.endswith(TRANSCRIPTION_SUFFIX):
        parser.error("input must end in .transcription.json")
    name = args.input.name.removesuffix(TRANSCRIPTION_SUFFIX)
    structure_path = args.struct or args.input.with_name(f"{name}.struct.json")
    document = load_json(args.input)
    structure = load_json(structure_path) if args.struct or structure_path.is_file() else {}
    source, timing_source = document.get("source_sha256"), structure.get("source_sha256")
    if source and timing_source and source != timing_source:
        message = f"Structure belongs to a different recording: {structure_path}"
        if args.struct:
            raise ValueError(message)
        print(f"{message}; using fallback tempo and meter", file=sys.stderr)
        structure = {}

    score = build_score(document, structure, name, args.bpm, args.meter)
    outdir = args.outdir or args.input.parent
    outdir.mkdir(parents=True, exist_ok=True)
    musicxml = outdir / f"{name}.transcribed.musicxml"
    with TemporaryDirectory(dir=outdir) as tempdir:
        temporary_score = Path(tempdir) / musicxml.name
        score.write("musicxml", fp=temporary_score)
        temporary_score.replace(musicxml)
    print(musicxml, flush=True)
    if args.mscz:
        write_project(musicxml.resolve(), outdir / f"{name}.transcribed.mscz",
                      args.musescore_bin, args.overwrite_project)


if __name__ == "__main__":
    try:
        main()
    except (ImportError, KeyError, OSError, TypeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"Transcription score export failed: {exc}", file=sys.stderr)
        sys.exit(2)
