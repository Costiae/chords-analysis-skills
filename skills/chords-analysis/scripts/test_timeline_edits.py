from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from review_publish import read, write
from timeline_edits import SCHEMA, apply_patch, editor_segments


class TimelineEditsTest(unittest.TestCase):
    def setUp(self):
        self.doc = {
            "song": {"source_sha256": "audio", "duration_sec": 2.},
            "chords": [
                {"start": .1, "end": 1., "label": "C:maj", "section": "verse"},
                {"start": 1., "end": 2.1, "label": "N", "section": "verse"},
            ],
            "structure": {"segments": [{"start": 0., "end": 2., "label": "verse", "key": "C major"}]},
        }
        self.patch = {"schema": SCHEMA, "source_sha256": "audio", "baseline_sha256": "analysis",
                      "segments": [[0, 100, "N"], [100, 700, "C:maj"],
                                   [700, 1100, "B♭:6/9/F"], [1100, 2000, "N"]]}
        self.grid = {"beats": [.1, .7, 1.25], "downbeats": [.1]}

    def test_chord_projection_preserves_gap_adjusts_timing_and_normalizes_symbols(self):
        self.assertEqual(editor_segments(self.doc), [[0, 100, "N"], [100, 1000, "C:maj"], [1000, 2000, "N"]])
        result = apply_patch(self.doc, self.patch, "analysis", self.grid, "example")
        row = result["chords"][2]
        self.assertEqual((row["label"], row["start"], row["end"]), ("Bb:6/9/F", .7, 1.1))
        self.assertEqual((row["bar"], row["beat"], row["confidence"]), (1, 2, "manual"))
        self.assertEqual(result["chords"][-1]["end"], 2)
        self.assertEqual(self.doc["chords"][-1]["end"], 2.1)

    def test_stale_and_discontinuous_edits_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "analysis changed"):
            apply_patch(self.doc, self.patch, "late", self.grid, "example")
        self.patch["segments"][2][0] -= 1
        with self.assertRaisesRegex(ValueError, "no overlaps"):
            apply_patch(self.doc, self.patch, "analysis", self.grid, "example")

    def test_normal_formatting_preserves_an_existing_manual_timeline(self):
        formatter = import_module("02_format")
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            published = folder / "song.chords.json"
            revised = apply_patch(self.doc, self.patch, "analysis", self.grid, "example")
            write(published, revised)
            raw = folder / "song.raw.json"
            write(raw, {"song": {"source_sha256": "audio"}, "chords": []})
            formatter.process(raw, folder, None, None)
            self.assertEqual(read(published), revised)


if __name__ == "__main__":
    unittest.main()
