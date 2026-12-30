import json
from pathlib import Path
import tempfile
import unittest

from cross_verify import compare_occurrences, inspect
from separation import source_id


class SpanEvidenceTest(unittest.TestCase):
    def test_repeat_alignment_follows_inserted_beat_and_preserves_changed_harmony(self):
        import numpy as np
        import soundfile as sf

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "track.chords.json"
            audio = path.with_name("track.wav")
            rate = 11025
            reference = np.random.default_rng(77).integers(0, 12, (25, 2))
            reference[10] = [5, 7]
            repeat = np.insert(reference, 7, [1, 2], axis=0)
            repeat[11] = [11, 10]
            repeat = (repeat + 2) % 12

            def synth(pitches, samples_per_beat):
                t = np.arange(samples_per_beat) / rate
                return np.concatenate([
                    sum(.22 * np.sin(2 * np.pi * 440 * 2 ** ((base + pc - 69) / 12) * t)
                        for base, pc in zip((36, 72), beat))
                    for beat in pitches
                ])

            wave = np.concatenate([synth(reference, 4800), synth(repeat, 5500)])
            sf.write(audio, wave, rate)
            beats = (np.r_[np.arange(25) * 4800, 25 * 4800 + np.arange(27) * 5500] / rate).tolist()
            digest = source_id(audio)
            path.write_text(json.dumps({"song": {"source_sha256": digest, "duration_sec": beats[-1]},
                                        "chords": [{"start": beats[36], "end": beats[37], "label": "B:maj"}]}))
            path.with_name("track.struct.json").write_text(json.dumps({"source_sha256": digest, "beats": beats}))
            path.with_name("track.materials.json").write_text(json.dumps({"segments": [
                {"start": beats[0], "end": beats[25], "material": "A"},
                {"start": beats[25], "end": beats[-1], "material": "A"},
            ]}))
            packet = inspect(path, beats[10], beats[11])
            match, = compare_occurrences(path, packet, audio)["occurrences"]
            self.assertEqual(match["status"], "matched")
            self.assertAlmostEqual(match["seconds"][0], beats[36], places=5)
            self.assertEqual(match["transpose_semitones"], 2)
            self.assertLess(match["queried_beats_similarity"]["upper"], .2)
            self.assertEqual(match["evidence"]["chord_estimates"][0]["label"], "B:maj")
            with self.assertRaisesRegex(ValueError, "fingerprint-matched"):
                compare_occurrences(path, packet, path)

    def test_no_chord_votes_distinguish_sustaining_and_starting_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "track.chords.json"
            path.write_text(json.dumps({
                "song": {"duration_sec": 3},
                "chords": [{"start": 0, "end": 3, "label": "N"}],
                "ensemble": {"engines": ["a", "b"], "intervals": [
                    {"start": 0, "end": 1, "a": "C:maj", "b": "N"},
                    {"start": 1, "end": 2, "a": "N", "b": "N"},
                    {"start": 2, "end": 3, "a": "N", "b": "N"},
                ]},
            }))
            path.with_name("track.transcription.json").write_text(json.dumps({
                "notes": [
                    {"start": .2, "end": 1.6, "midi": 48, "stem": "mix"},
                    {"start": 1.2, "end": 1.8, "midi": 60, "stem": "mix"},
                    {"start": 2.1, "end": 2.2, "midi": 38, "stem": "drums"},
                ],
            }))
            first, overlap, empty = inspect(path, .5, 3)["no_chord_claims"]
            self.assertEqual(first["engine_labels"], ["C:maj", "N"])
            self.assertEqual(first["pitched_note_candidates"]["transcription.mix"],
                             {"overlapping": 1, "starting_inside": 0})
            self.assertEqual(overlap["engine_labels"], ["N"])
            self.assertEqual(overlap["pitched_note_candidates"]["transcription.mix"],
                             {"overlapping": 2, "starting_inside": 1})
            self.assertEqual(empty["pitched_note_candidates"], {})

    def test_legacy_votes_and_shared_bass(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)

            def write(kind, data):
                path = folder / ("track." + kind + ".json")
                path.write_text(json.dumps(data))
                return path

            song = {"source_sha256": "original", "duration_sec": 2}
            src = write("chords", {"song": song, "chords": [{"start": 0, "end": 2, "label": "C:min"}]})
            write("raw", {"song": song, "ensemble": {"engines": ["a", "b"], "intervals": [
                {"start": 0, "end": 1, "a": "C:maj", "b": "C:min"},
                {"start": 1, "end": 2, "a": "F:maj", "b": "F:maj"}]}})
            note = {"start": .6, "end": 1.2, "midi": 39}
            write("voices", {"source_sha256": "original", "bass": {"notes": [note]}})
            write("transcription", {"source_sha256": "original", "stems": {"bass": {"note_source": "voices"}},
                                    "notes": [dict(note, stem="bass"), dict(note, stem="drums")]})
            write("struct", {"source_sha256": "other", "beats": [.75]})
            write("materials", {"segments": [{"start": 0, "end": 1, "material": "A"},
                                             {"start": 1, "end": 2, "material": "A"}]})
            result = inspect(src, .5, 1)
            self.assertEqual(result["engine_votes"]["file"], "track.raw.json")
            self.assertEqual(len(result["engine_votes"]["rows"]), 1)
            contrast, = result["comparisons"]
            self.assertEqual(contrast["candidate_tones_beyond_common"], {"C:maj": ["E"], "C:min": ["Eb"]})
            self.assertEqual(list(contrast["matching_note_candidates"]), ["voices.bass"])
            self.assertEqual(result["note_estimates"]["transcription.bass"]["copied_from"], "voices.bass")
            self.assertEqual(result["artifacts"]["struct"]["status"], "different_recording")
            self.assertEqual(result["beats"], [])
            self.assertEqual(result["artifacts"]["materials"]["status"], "unverified_recording")
            self.assertEqual(result["derived_context"]["repeat_search_regions"][0]["start"], 1)
            with self.assertRaises(ValueError):
                inspect(src, 1.5, 2.5)

    def test_repeat_alignment_falls_back_to_struct_segments_without_materials(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src = folder / "track.chords.json"
            song = {"source_sha256": "orig", "duration_sec": 40}
            src.write_text(json.dumps({"song": song, "chords": [{"start": 10, "end": 12, "label": "C:min"}]}))
            (folder / "track.struct.json").write_text(json.dumps({
                "source_sha256": "orig",
                "beats": [float(i) for i in range(40)],
                "segments": [
                    {"start": 0.0, "end": 8.0, "label": "intro"},
                    {"start": 8.0, "end": 20.0, "label": "chorus"},
                    {"start": 20.0, "end": 32.0, "label": "chorus"},
                    {"start": 32.0, "end": 40.0, "label": "end"},
                ],
            }))
            result = inspect(src, 10.0, 12.0)
            ctx = result["derived_context"]
            self.assertEqual(len(ctx["material_segments"]), 1)
            self.assertEqual(ctx["material_segments"][0]["label"], "chorus")
            self.assertEqual(len(ctx["repeat_search_regions"]), 1)
            self.assertEqual(ctx["repeat_search_regions"][0]["start"], 20.0)


if __name__ == "__main__":
    unittest.main()
