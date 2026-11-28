from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from score_analysis import notation_score
from transcription_score import build_score


class TranscriptionScoreTest(unittest.TestCase):
    def test_musicxml_retains_polyphonic_attacks_and_ties(self):
        notes = [
            {"start": 0.25, "end": 0.5, "midi": 48, "stem": "bass"},
            {"start": 1.25, "end": 1.75, "midi": 60, "stem": "piano"},
            {"start": 1.25, "end": 1.75, "midi": 64, "stem": "piano"},
            {"start": 1.375, "end": 1.5, "midi": 67, "stem": "piano"},
        ]
        score = build_score(
            {"schema": "transcription-v1", "notes": notes},
            {"downbeats": [0, 1.5, 3], "bpm": 120, "meter": 3},
            "Polyphonic example",
        )
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "draft.musicxml"
            score.write("musicxml", fp=path)
            parsed = notation_score(path)
        bass, piano = parsed["parts"]
        self.assertEqual((bass["name"], piano["name"]), ("Bass", "Piano candidate"))
        self.assertIn({"start_q": "0", "meter": [3, 4]}, piano["markers"])
        events = [event for event in piano["events"] if event["kind"] == "note"]
        self.assertEqual({(e["start_q"], e["duration_q"], tuple(e["midi"]),
                           e["heads"][0]["tie"]) for e in events}, {
            ("5/2", "1/2", (60, 64), "start"),
            ("11/4", "1/4", (67,), None),
            ("3", "1/2", (60, 64), "stop"),
        })
        held = next(e for e in events if e["start_q"] == "5/2")
        overlap = next(e for e in events if e["midi"] == [67])
        self.assertNotEqual(held["voice"], overlap["voice"])

    def test_keeps_notes_before_first_downbeat_and_after_rounding(self):
        score = build_score({"schema": "transcription-v1", "notes": [
            {"start": 0.25, "end": 0.50, "midi": 60, "stem": "mix"},
            {"start": 2.49, "end": 2.495, "midi": 62, "stem": "mix"},
        ]}, {"downbeats": [1, 2.5], "meter": 3}, "Recorded example")
        part = score.parts[0]
        self.assertEqual([(n.pitch.midi, n.getOffsetInHierarchy(part), n.quarterLength)
                          for n in part.recurse().notes], [(60, 1.5, 0.5), (62, 6.0, 0.25)])


if __name__ == "__main__":
    unittest.main()
