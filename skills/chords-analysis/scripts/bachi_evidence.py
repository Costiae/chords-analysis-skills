"""Run a local BACHI checkout on measured notes and map its beats to the recording."""
import argparse
import json
import math
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import numpy as np

from harmony import QUALITY_INTERVALS, canonical_quality, pc_index
from score_evidence import read, transcription_for
from separation import source_id
from transcription_score import time_grid


def parse_predictions(text, grid, duration):
    points = [(float(q), t) for q, t in grid.recording_timeline(grid.bars)]
    quarters, seconds = zip(*points)
    quality_alias = {"M": "maj", "m": "min", "D7": "7", "M7": "maj7", "m7": "min7",
                     "mM7": "minmaj7", "h7": "hdim7", "d7": "dim7"}
    transitions = []
    for line in text.splitlines():
        if not line.strip():
            continue
        position, label = line.split()
        quarter = float(position)
        if not math.isfinite(quarter) or not 0 <= quarter <= quarters[-1] + .01:
            raise ValueError(f"BACHI beat is outside the input grid: {position}")
        at = round(float(np.interp(quarter, quarters, seconds)), 6)
        if transitions and at <= transitions[-1][0]:
            raise ValueError("BACHI predictions must have strictly increasing beats")
        root, quality, bass = label.split("_")
        if root == "N":
            rendered = "N"
        else:
            root, bass = root.replace("-", "b"), bass.replace("-", "b")
            quality = quality_alias.get(quality, canonical_quality(quality))
            try:
                root_pc = pc_index(root)
                bass_pc = pc_index(bass)
            except ValueError:
                bass_pc = None
                try:
                    root_pc = pc_index(root)
                except ValueError:
                    root_pc = None
            rendered = f"{root}:{quality}" if root_pc is not None and quality in QUALITY_INTERVALS else None
            if rendered and bass_pc is not None and bass_pc != root_pc:
                rendered += "/" + bass
        transitions.append((at, rendered, label))
    rows = []
    for (a, label, raw), (b, _, _) in zip(transitions, transitions[1:] + [(duration, None, None)]):
        a, b = max(0., a), min(duration, b)
        if a < b:
            rows.append({"start": a, "end": b, "label": label, "raw_label": raw})
    return rows


def write_input(path, notes, grid, duration):
    from pretty_midi import Instrument, Note, PrettyMIDI

    midi = PrettyMIDI(initial_tempo=120.)
    part = Instrument(0)
    for note in notes:
        if note.get("stem") == "drums" or not 21 <= note["midi"] <= 108:
            continue
        start = grid.time_to_pos(max(grid.start, note["start"]))
        end = grid.time_to_pos(min(duration, note["end"]))
        if start is not None and end is not None and end > start:
            # A fixed MIDI tempo encodes the metrical positions that BACHI reads.
            part.notes.append(Note(80, note["midi"], float(start - grid.pickup_padding) / 2,
                                   float(end - grid.pickup_padding) / 2))
    if not part.notes:
        raise ValueError("No pitched transcription notes within the BACHI input range")
    midi.instruments.append(part)
    midi.write(str(path))


def run(chords, checkout, checkpoint, python):
    doc = read(chords)
    song = doc["song"]
    digest = song.get("source_sha256")
    name = chords.name.removesuffix(".chords.json")
    note_file = chords.with_name(name + ".transcription.json")
    note_digest = source_id(note_file) if note_file.is_file() else None
    notes = transcription_for(chords, digest)
    struct_file = chords.with_name(name + ".struct.json")
    structure = read(struct_file) if struct_file.is_file() else {}
    if not notes or structure.get("source_sha256") != digest:
        raise ValueError("BACHI requires a matching transcription and structure grid")
    grid_digest = source_id(struct_file)
    duration = song.get("duration_sec") or max(c["end"] for c in doc["chords"])
    grid = time_grid(structure, duration, song.get("tempo_bpm") or 120, song.get("meter") or 4)
    with TemporaryDirectory(dir=chords.parent) as temp:
        folder = Path(temp).resolve()
        midi = folder / "notes.mid"
        write_input(midi, notes["notes"], grid, duration)
        subprocess.run([python, str(checkout / "inference.py"), "--input", str(midi),
                        "--output", str(folder), "--checkpoint_dir", str(checkpoint),
                        "--device", "cpu", "--num_workers", "0"], cwd=checkout, check=True)
        rows = parse_predictions((folder / "notes.txt").read_text(encoding="utf-8"), grid, duration)
        if not rows:
            raise ValueError("BACHI produced no mapped intervals")
        if source_id(note_file) != note_digest or source_id(struct_file) != grid_digest:
            raise ValueError("Transcription or grid changed during BACHI inference")
        draft = folder / "result.json"
        draft.write_text(json.dumps({"engine": "BACHI", "source_sha256": digest,
                                     "transcription_sha256": note_digest, "structure_sha256": grid_digest,
                                     "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
        destination = chords.with_name(name + ".bachi.json")
        draft.replace(destination)
    return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chords", type=lambda p: Path(p).resolve())
    parser.add_argument("--checkout", type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--checkpoint", type=lambda p: Path(p).resolve(), required=True)
    parser.add_argument("--python", default=sys.executable, help="Absolute path to the BACHI Python executable")
    args = parser.parse_args()
    try:
        if not args.chords.name.endswith(".chords.json"):
            raise ValueError("Use a .chords.json file")
        if not (args.checkout / "inference.py").is_file() or not (args.checkpoint / "best_model.pt").is_file():
            raise ValueError("BACHI checkout or checkpoint is missing; point to locally installed files")
        print(run(args.chords, args.checkout, args.checkpoint, args.python))
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")
