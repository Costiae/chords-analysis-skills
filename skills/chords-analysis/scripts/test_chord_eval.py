import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

eval_mod = importlib.import_module("05_eval")


class ChordEvalTest(unittest.TestCase):
    def test_parse_chord_label_preserves_slash_bass_and_enharmonics(self):
        c1 = eval_mod.parse_chord_label("C:maj/E")
        self.assertEqual(c1["root_pc"], 0)
        self.assertEqual(c1["bass_pc"], 4)
        self.assertTrue(c1["is_inversion"])
        self.assertEqual(c1["harte"], "C:maj/3")

        c2 = eval_mod.parse_chord_label("C#:maj/E#")
        self.assertEqual(c2["root_pc"], 1)
        self.assertEqual(c2["bass_pc"], 5)
        self.assertEqual(c2["harte"], "C#:maj/3")

        c3 = eval_mod.parse_chord_label("G:7/b7")
        self.assertEqual(c3["root_pc"], 7)
        self.assertEqual(c3["bass_pc"], 5)
        self.assertEqual(c3["harte"], "G:7/b7")

        c4 = eval_mod.parse_chord_label("F:6/9")
        self.assertEqual(c4["root_pc"], 5)
        self.assertEqual(c4["bass_pc"], 5)
        self.assertFalse(c4["is_inversion"])
        self.assertEqual(c4["harte"], "F:maj6(9)")

        c5 = eval_mod.parse_chord_label("N")
        self.assertTrue(c5["is_no_chord"])
        self.assertEqual(c5["harte"], "N")

    def test_inversion_and_error_breakdown_metrics_are_exact(self):
        # 7 spans x 2.0s = 14.0s covering every error category exactly once
        ref_s = [0.0, 2.0, 4.0, 6.0, 8.0, 10.0, 12.0]
        ref_e = [2.0, 4.0, 6.0, 8.0, 10.0, 12.0, 14.0]
        ref_l = ["C:maj/E", "F:min7/C", "G:7", "A:min", "N", "D:min", "E:maj"]

        est_s = [0.0, 2.0, 4.0, 6.0, 8.0, 10.0, 12.0]
        est_e = [2.0, 4.0, 6.0, 8.0, 10.0, 12.0, 14.0]
        est_l = ["C:maj/E", "F:min7",   "G:maj", "A:maj", "C:maj", "N", "B:maj"]
        # Categories: exact(2), bass_only(2), quality_ext(2), third_flip(2), false_fill(2), missed(2), root_err(2)

        res = eval_mod.evaluate_pair(ref_s, ref_e, ref_l, est_s, est_e, est_l, vocab="mirex")
        eb = res["error_breakdown"]
        self.assertEqual(eb["annotated_seconds"], 14.0)
        self.assertEqual(eb["exact_match_seconds"], 2.0)
        self.assertEqual(eb["bass_only_error_seconds"], 2.0)
        self.assertEqual(eb["quality_extension_error_seconds"], 2.0)
        self.assertEqual(eb["third_flip_seconds"], 2.0)
        self.assertEqual(eb["false_fill_seconds"], 2.0)
        self.assertEqual(eb["missed_chord_seconds"], 2.0)
        self.assertEqual(eb["root_error_seconds"], 2.0)

        bm = res["bass_metrics"]
        self.assertEqual(bm["inversion_ref_seconds"], 4.0)
        self.assertEqual(bm["inversion_est_seconds"], 2.0)
        self.assertEqual(bm["inversion_correct_seconds"], 2.0)
        self.assertAlmostEqual(bm["inversion_accuracy"], 0.5, places=4)
        self.assertAlmostEqual(bm["inversion_precision"], 1.0, places=4)
        self.assertAlmostEqual(bm["inversion_f1"], 2 / 3, places=4)
        # mir_eval should penalize missing F:min7/C bass in *_inv scores relative to non-inv
        self.assertGreater(res["scores"]["majmin"], res["scores"]["majmin_inv"])

    def test_boundary_matching_merges_adjacent_duplicates_and_respects_tolerance(self):
        ref_s = [0.0, 2.0, 4.0, 6.0]
        ref_e = [2.0, 4.0, 6.0, 8.0]
        ref_l = ["C:maj", "C:maj", "G:7", "C:maj"]  # true interior boundaries: 4.0, 6.0

        est_s = [0.0, 4.10, 6.50]
        est_e = [4.10, 6.50, 8.0]
        est_l = ["C:maj", "G:7", "C:maj"]  # 4.10 matches 4.0 (0.10<=0.25), 6.50 misses 6.0 (0.50>0.25)

        bd = eval_mod.evaluate_boundaries(ref_s, ref_e, ref_l, est_s, est_e, est_l, tolerance=0.25)
        self.assertEqual(bd["ref_count"], 2)
        self.assertEqual(bd["est_count"], 2)
        self.assertEqual(bd["matched"], 1)
        self.assertAlmostEqual(bd["precision"], 0.5, places=4)
        self.assertAlmostEqual(bd["recall"], 0.5, places=4)
        self.assertAlmostEqual(bd["f1"], 0.5, places=4)
        self.assertAlmostEqual(bd["median_abs_error_ms"], 100.0, places=1)

    def test_manifest_mode_groups_splits_styles_and_beats(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.ref.lab").write_text("0.0 2.0 C:maj/E\n2.0 4.0 G:7\n", encoding="utf-8")
            (root / "a.pred.json").write_text(json.dumps({
                "chords": [
                    {"start": 0.0, "end": 2.0, "label": "C:maj/E"},
                    {"start": 2.0, "end": 4.0, "label": "G:7"},
                ]
            }), encoding="utf-8")
            (root / "a.beats.txt").write_text("0.5\n1.0\n1.5\n2.0\n", encoding="utf-8")
            (root / "a.struct.json").write_text(json.dumps({"beats": [0.51, 1.0, 1.52, 2.0]}), encoding="utf-8")

            (root / "b.ref.lab").write_text("0.0 4.0 A:min\n", encoding="utf-8")
            (root / "b.pred.lab").write_text("0.0 4.0 A:maj\n", encoding="utf-8")

            manifest = root / "bench.json"
            manifest.write_text(json.dumps({
                "schema": "chord-benchmark-v1",
                "name": "mini-bench",
                "clips": [
                    {"id": "clip-a", "pred": "a.pred.json", "reference": "a.ref.lab",
                     "split": "dev", "style": "pop", "beats_pred": "a.struct.json", "beats_ref": "a.beats.txt"},
                    {"id": "clip-b", "pred": "b.pred.lab", "reference": "b.ref.lab",
                     "split": "test", "style": "jazz"},
                ],
            }), encoding="utf-8")

            report = eval_mod.evaluate_manifest(manifest, vocab="mirex", boundary_tol=0.25)
            self.assertEqual(report["schema"], "chord-eval-set-v1")
            self.assertEqual(report["aggregate"]["clip_count"], 2)
            self.assertEqual(report["aggregate"]["error_breakdown"]["annotated_seconds"], 8.0)
            self.assertEqual(report["aggregate"]["error_breakdown"]["exact_match_seconds"], 4.0)
            self.assertEqual(report["aggregate"]["error_breakdown"]["third_flip_seconds"], 4.0)
            self.assertEqual(report["aggregate"]["beat_metrics"]["mean_f_measure"], 1.0)
            self.assertIn("dev", report["by_split"])
            self.assertIn("test", report["by_split"])
            self.assertIn("jazz", report["by_style"])
            md = eval_mod.render_markdown(report)
            self.assertIn("clip-a", md)
            self.assertIn("clip-b", md)
            self.assertIn("Error Breakdown", md)


if __name__ == "__main__":
    unittest.main()
