from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree as ET

from score_alignment import performance
from score_analysis import notation_score
from transcription_score import build_score, load_piano_midi


class TranscriptionScoreTest(unittest.TestCase):
    def test_piano_midi_engraves_two_staves_as_one_instrument(self):
        import pretty_midi

        performance = pretty_midi.PrettyMIDI()
        instrument = pretty_midi.Instrument(0)
        instrument.notes = [pretty_midi.Note(90, pitch, 0.25, 0.75) for pitch in (45, 76)]
        performance.instruments.append(instrument)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "take.piano.mid"
            performance.write(str(path))
            score = build_score(load_piano_midi(path), {}, "Piano example")
            xml = ET.parse(score.write("musicxml", fp=path.with_suffix(".musicxml")))
        self.assertEqual(len(xml.findall("part")), 1)
        self.assertEqual(xml.findtext("part/measure/attributes/staves"), "2")
        self.assertEqual({x.findtext("staff") for x in xml.findall(".//note[pitch]")}, {"1", "2"})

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
        self.assertEqual((bass["name"], piano["name"]), ("Demucs bass candidate", "Piano candidate"))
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

    def test_printed_tempos_ignore_one_slow_bar_and_keep_sustained_change(self):
        downbeats = [0]
        for duration in [1.5] * 6 + [2.19] + [1.5] * 6 + [1.8] * 6:
            downbeats.append(downbeats[-1] + duration)
        score = build_score({"schema": "transcription-v1", "notes": [
            {"start": 0.35, "end": 1, "midi": 60, "stem": "mix"},
            {"start": downbeats[-1] - 0.5, "end": downbeats[-1], "midi": 64, "stem": "mix"},
        ]}, {"downbeats": downbeats, "beats": [0, 0.35, 1, 1.5], "meter": 3}, "Tempo example")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "draft.musicxml"
            score.write("musicxml", fp=path)
            xml = ET.parse(path)
            visible = [m.text for m in xml.findall(".//metronome/per-minute")]
            parsed = notation_score(path)
        self.assertEqual(visible, ["120", "100"])
        part = parsed["parts"][0]
        first_note = next(e for e in part["events"] if e["kind"] == "note")
        self.assertEqual(first_note["start_q"], "1")
        _, _, _, _, seconds = performance(parsed)
        self.assertAlmostEqual(seconds(1), 0.35, places=6)
        self.assertAlmostEqual(seconds(2), 1.0, places=6)
        self.assertAlmostEqual(seconds(21), downbeats[7], places=6)


if __name__ == "__main__":
    unittest.main()
