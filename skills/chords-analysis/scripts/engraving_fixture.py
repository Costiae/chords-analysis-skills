#!/usr/bin/env python3
"""Render the dense-piano reference example and check it against independent MIDI events."""

import argparse
from fractions import Fraction
from pathlib import Path

from performance_midi import check_score_midi, write_note_midi
from score_grid import Grid
from score_sheet import export_sheet


FIXTURE = Path(__file__).resolve().parents[1] / "references/fixtures/dense-piano.musicxml"

# Start and release are in 24ths of a quarter note, independent of the XML parser.
NOTE_GROUPS = (
    (0, 8, (74,)), (8, 16, (77,)), (16, 24, (76,)),
    (0, 12, (62,)), (12, 24, (59,)), (0, 72, (54,)),
    (24, 36, (72,)), (36, 48, (69,)), (48, 60, (64,)), (60, 72, (60,)),
    (72, 84, (71, 73, 74, 75, 79)), (84, 96, (74,)), (96, 108, (77,)),
    (108, 120, (69,)), (120, 132, (71,)), (132, 144, (72,)),
    (72, 108, (48,)), (108, 144, (43,)),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("outdir", type=Path)
    args = parser.parse_args()
    args.outdir.mkdir(parents=True, exist_ok=True)
    score = args.outdir / FIXTURE.name
    midi = score.with_suffix(".mid")
    score.write_bytes(FIXTURE.read_bytes())

    meters = [{"time": 0, "numerator": 3, "denominator": 4},
              {"time": 3, "numerator": 6, "denominator": 8}]
    grid = Grid([0, 3, 6], 3, 6, bpm=60, meter_map=meters)
    notes = [{"start": Fraction(start, 24), "end": Fraction(end, 24),
              "midi": pitch, "stem": "piano"}
             for start, end, pitches in NOTE_GROUPS for pitch in pitches]
    write_note_midi(midi, notes, grid, {}, score_bars=grid.bars)
    check_score_midi(score, midi)
    print(f"Verified {len(notes)} pitches, attacks and releases against {midi.name}", flush=True)

    outputs = export_sheet(score, midi=midi, title="密集钢琴谱验收样例", lang="zh-CN")
    if score.with_suffix(".pdf") not in outputs:
        parser.exit(1, "The engraving fixture PDF could not be rendered.\n")


if __name__ == "__main__":
    main()
