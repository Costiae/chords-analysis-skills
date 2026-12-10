import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import instrumentation
import run_all


class InstrumentationTest(unittest.TestCase):
    def report(self, scores):
        evidence, ensemble, profile = instrumentation.infer_ensemble(
            [{"scores": sample} for sample in scores])
        return {"status": "analyzed", "ensemble": ensemble,
                "recommended_profile": profile, "families": evidence, "source_sha256": "test"}

    def test_selects_solo_and_mixed_profiles_from_repeated_family_evidence(self):
        piano = self.report([{"piano": .63, "guitar": .1}] * 10)
        self.assertEqual(instrumentation.select_profile(piano)["profile"], "mix")
        self.assertTrue(instrumentation.select_profile(piano)["piano_solo"])
        guitar_band = self.report([{"guitar": .74, "drums": .63, "bass": .55}] * 10)
        self.assertEqual(instrumentation.select_profile(guitar_band)["separation_models"],
                         ["htdemucs", "htdemucs_6s"])
        vocal_band = self.report([{"vocals": .74, "drums": .63, "bass": .55}] * 10)
        self.assertEqual(instrumentation.select_profile(vocal_band)["profile"], "standard")
        self.assertEqual(instrumentation.select_profile(guitar_band, skip_stems=True)["profile"], "mix")

    def test_uncertain_and_unavailable_evidence_never_enables_piano_layout(self):
        uncertain = self.report([{"piano": .23, "guitar": .15}] * 10)
        selected = instrumentation.select_profile(uncertain)
        self.assertEqual(selected["profile"], "detailed")
        self.assertFalse(selected["piano_solo"])
        fallback = {"ensemble": "uncertain", "recommended_profile": "mix", "families": []}
        self.assertFalse(instrumentation.select_profile(fallback)["piano_solo"])

    def test_stem_evidence_preserves_the_mix_route_and_reports_residual_candidates(self):
        report = self.report([{"bass": .02, "drums": .01}] * 10)
        report["routing"] = instrumentation.select_profile(report)
        base = ({}, {"bass": Path("out/base-bass"), "other": Path("out/base-other")}, None)
        detail = ({}, {"bass": Path("out/detail-bass"), "other": Path("out/detail-other")}, None)
        scores = {"base-bass": {"bass": .7}, "base-other": {"piano": .6}, "detail-other": {"winds": .6}}

        def score_stem(path, *_):
            return 10, [{"scores": scores[path.name]}] * 10

        with patch.object(instrumentation, "cached_separation", side_effect=[base, detail]), \
                patch.object(instrumentation, "model_session", return_value=(None, [], None)), \
                patch.object(instrumentation, "audio_scores", side_effect=score_stem):
            evidence = instrumentation.check_stems(Path("mix"), Path("out"), report)
        self.assertTrue(evidence["bass"]["expected_family_supported"])
        self.assertFalse(report["families"][0]["detected"])
        self.assertEqual(report["ensemble"], "uncertain")
        self.assertIsNone(evidence["other"]["expected_family_supported"])
        self.assertEqual(evidence["other"]["families"][0]["family"], "winds")
        self.assertEqual(evidence["four_source_other"]["families"][0]["family"], "piano")

    def test_audio_entrypoint_runs_instrumentation_before_separation(self):
        band = self.report([{"guitar": .74, "drums": .63}] * 10)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            audio = root / "band.wav"
            audio.touch()
            calls = []

            def inspect(source):
                self.assertEqual(source, audio)
                calls.append(("instrumentation", []))
                return band

            def run(label, args):
                calls.append((label, args))
                return True

            argv = ["run_all.py", str(audio), "--outdir", directory, "--lang", "en"]
            with patch.object(run_all, "analyze_instrumentation", side_effect=inspect), \
                    patch.object(run_all, "run", side_effect=run), patch.object(sys, "argv", argv):
                run_all.main()
            self.assertEqual(calls[0][0], "instrumentation")
            self.assertGreater(next(i for i, (label, _) in enumerate(calls) if "stem candidates" in label), 0)
            transcription = next(args for label, args in calls if "basic-pitch" in label)
            self.assertEqual(transcription[transcription.index("--profile") + 1], "detailed")
            commands = {Path(args[0]).name: args for _, args in calls if args}
            for script in ("03_summarize.py", "04_map.py", "06_local_keys.py", "07_sections.py",
                           "08_score.py", "10_bundle.py", "11_player.py", "score_workbench.py"):
                with self.subTest(script=script):
                    args = commands[script]
                    self.assertEqual(args[args.index("--lang") + 1], "en")
            report = json.loads((root / "band.instrumentation.json").read_text())
            self.assertEqual(report["routing"]["stems"], list(instrumentation.DETAILED_STEMS))


if __name__ == "__main__":
    unittest.main()
