import json
import tempfile
import unittest
from pathlib import Path

from composition import analyze_composition
from score_alignment import align_score, performance
from score_analysis import compact_score
from score_workbench import apply_edits
from transcription_eval import evaluate


class WorkbenchTests(unittest.TestCase):
    def test_jazz_classical_and_modern_share_score_and_recompute_after_edit(self):
        chords = ("Dm7", "G7", "Cmaj9", None, "Db7", "Cmaj7")
        voicings = ([50, 60, 65], [43, 53, 59], [48, 52, 59, 72],
                     [48, 53, 58, 63], [49, 53, 59], [48, 52, 59])
        score = compact_score({"version": 1, "title": "Test", "time": [4, 4], "tempo": 120, "key": 0,
                               "bars": [{"chord": s} if s else {} for s in chords],
                               "tracks": [{"part": "keys_rh", "bar": n, "events": [[0, pitches, 4]]}
                                          for n, pitches in enumerate(voicings, 1)]})
        score["source"] = {"sha256": "fixture"}
        before = analyze_composition(score)
        self.assertTrue(before["classical"][0]["perfect_conditions"])
        self.assertEqual({i["kind"] for i in before["jazz"]},
                         {"ii-V-I", "extended-voicing", "tritone-substitution-candidate", "guide-tone-resolution-candidate"})
        self.assertTrue(any(i.get("voicing") == "quartal-stack-candidate" for i in before["modern"]))
        edits = {"schema": "score-edits-v1", "source_sha256": "fixture",
                 "edits": [{"part": "keys_rh", "event": 2, "midi": [48, 52, 59, 71]}]}
        after = analyze_composition(apply_edits(score, edits))
        self.assertFalse(after["classical"][0]["perfect_conditions"])
        self.assertEqual(score["parts"][3]["events"][2]["midi"][-1], 72)

    def test_audio_alignment_preserves_repeated_measure_and_compound_beat(self):
        import numpy as np
        import soundfile as sf

        score = compact_score({"version": 1, "title": "Repeated", "time": [6, 8], "tempo": 150,
                               "bars": [{}, {}], "tracks": [
                                   {"part": "keys_rh", "bar": 1, "events": [[0, [60, 64, 67], 3]]},
                                   {"part": "keys_rh", "bar": 2, "events": [[0, [62, 65, 69], 3]]}]})
        order = [1, 2, 1, 2]
        bars, _, _, _, _ = performance(score, order)
        self.assertEqual([(b["measure"], b["occurrence"]) for b in bars], [("1", 1), ("2", 1), ("1", 2), ("2", 2)])
        signal = []
        for duration, pitches in zip((1, 1.4, 1.25, 1.1), ([60, 64, 67], [62, 65, 69]) * 2):
            t = np.arange(round(duration * 22050)) / 22050
            signal.append(sum(np.sin(2 * np.pi * 440 * 2 ** ((p - 69) / 12) * t) for p in pitches) * .1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "recorded.wav"
            sf.write(path, np.concatenate(signal), 22050)
            result = align_score(score, path, order, [{"q": "6", "seconds": 2.4}], max_frames=200)
        actual = result["measures"]
        self.assertEqual(actual[2]["start_seconds"], 2.4)
        self.assertEqual(actual[2]["beat_unit_q"], "3/2")
        self.assertAlmostEqual(actual[1]["start_seconds"], 1, delta=.18)

    def test_benchmark_reports_offsets_octave_errors_and_per_drum_class(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reference = [{"start": 0.2, "end": 1, "midi": 60, "stem": "piano"},
                         {"start": 1.2, "end": 2, "midi": 62, "stem": "piano"},
                         {"start": .25, "end": .33, "midi": 35, "stem": "drums"}]
            estimates = [dict(reference[0], end=.5), dict(reference[1], midi=74), dict(reference[2], midi=36)]
            manifest = {"schema": "transcription-benchmark-v1", "clips": [{"id": "test", "annotation_source": "fixture",
                        "reference": "manual.json", "predictions": {"m": "detected.json"}, "drum_map": {"35": 36}}]}
            for filename, value in (("manifest.json", manifest), ("manual.json", reference), ("detected.json", estimates)):
                (root / filename).write_text(json.dumps(value), encoding="utf-8")
            result = evaluate(root / "manifest.json", root / "bench.json")
        tracks = result["clips"][0]["predictions"]["m"]
        self.assertEqual(tracks["piano"]["pitch_onset"]["f1"], .5)
        self.assertEqual(tracks["piano"]["with_offsets"]["f1"], 0)
        self.assertEqual(tracks["piano"]["octave_error_candidates"], 1)
        self.assertEqual(tracks["drums"]["drum_classes"][36]["f1"], 1)


if __name__ == "__main__":
    unittest.main()
