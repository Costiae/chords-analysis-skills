import importlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from separation import FOUR_STEMS, cached_separation, separate_stems

transcription = importlib.import_module("01e_transcribe")


class TranscriptionTests(unittest.TestCase):
    def test_default_uses_original_even_when_candidate_cache_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / "take.wav"
            audio.write_bytes(b"real source fingerprint")
            event = {"start": 0.1, "end": 0.5, "midi": 60, "velocity": 0.5}
            with patch.object(transcription, "cached_separation") as cache, \
                    patch.object(transcription, "transcribe", return_value=[event]) as predict:
                self.assertTrue(transcription.process(audio, root, [], 0.5, 0.3, 60))
            cache.assert_not_called()
            self.assertEqual(predict.call_args.args[0], audio)
            result = json.loads((root / "take.transcription.json").read_text())
            self.assertEqual(result["status"], "mix-only-draft")
            self.assertEqual(result["stems"]["mix"]["midi"], "take.midi")
            self.assertEqual([p.name for p in root.glob("*.midi")], ["take.midi"])

    def test_format_resets_beat_per_bar_and_ignores_mismatched_transcription(self):
        format_chords = importlib.import_module("02_format")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "take.raw.json"
            raw.write_text(json.dumps({
                "song": {"title": "take", "duration_sec": 4, "source_sha256": "this-take"},
                "chords": [{"start": 2.0, "end": 4.0, "label": "C:maj"}],
            }))
            structure = root / "take.struct.json"
            structure.write_text(json.dumps({
                "beats": [i * 0.5 for i in range(8)], "downbeats": [0, 2], "meter": 4,
            }))
            notes = root / "take.transcription.json"
            notes.write_text(json.dumps({"source_sha256": "other-take", "notes": [{}]}))
            format_chords.process(raw, root, None, structure, transcription_file=notes)
            result = json.loads((root / "take.chords.json").read_text())
        self.assertEqual((result["chords"][0]["bar"], result["chords"][0]["beat"]), (2, 1))
        self.assertNotIn("transcription", result)

    def test_midi_uses_filtered_events_with_original_onsets(self):
        import pretty_midi

        raw = [
            {"start": 0.05, "end": 0.45, "midi": 60, "velocity": 0.5},
            {"start": 0.06, "end": 0.12, "midi": 64, "velocity": 0.4},
            {"start": 0.20, "end": 0.65, "midi": 62, "velocity": 0.7},
        ]
        notes = transcription.filter_events(raw, duration=0.6, monophonic=True)
        self.assertEqual([(n["start"], n["end"], n["midi"]) for n in notes],
                         [(0.05, 0.20, 60), (0.20, 0.60, 62)])
        self.assertEqual(raw[0]["end"], 0.45)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voice.mid"
            transcription.midi_from_notes(notes, "vocals").write(str(path))
            exported = pretty_midi.PrettyMIDI(str(path)).instruments[0].notes
        self.assertEqual(len(exported), len(notes))
        for played, event in zip(exported, notes):
            self.assertEqual(played.pitch, event["midi"])
            self.assertAlmostEqual(played.start, event["start"], delta=0.002)
            self.assertAlmostEqual(played.end, event["end"], delta=0.002)

    def test_stereo_cache_validates_source_and_stem_length(self):
        import numpy as np
        import soundfile as sf

        def separate(mix, *, sample_rate, model):
            self.assertEqual(sample_rate, 44100)
            self.assertEqual(mix.shape[0], 2)
            self.assertFalse(mix[0].equal(mix[1]))
            return mix, {name: mix for name in FOUR_STEMS}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / "stereo.wav"
            wave = np.column_stack((np.full(480, 0.3), np.full(480, 0.1)))
            sf.write(audio, wave, 48000)
            with patch("demucs_infer.separate_tensor", side_effect=separate) as model:
                first = separate_stems(audio, root)
                self.assertEqual(first[0]["frames"], 441)
                self.assertEqual(separate_stems(audio, root)[2], first[2])
                self.assertEqual(model.call_count, 1)
                sf.write(first[1]["bass"], wave[:2], 44100)
                self.assertIsNone(cached_separation(audio, root))
                self.assertNotEqual(separate_stems(audio, root)[1], first[1])
                sf.write(audio, wave * 0.5, 48000)
                self.assertIsNone(cached_separation(audio, root))
                self.assertNotEqual(separate_stems(audio, root)[2], first[2])


if __name__ == "__main__":
    unittest.main()
