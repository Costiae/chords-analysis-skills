import importlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pipeline_io
import run_all


class PipelineReliabilityTest(unittest.TestCase):
    def test_atomic_write_preserves_previous_file_on_error(self):
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "data.json"
            pipeline_io.atomic_write_json(target, {"ok": 1})
            self.assertEqual(json.loads(target.read_text()), {"ok": 1})
            with patch.object(pipeline_io.os, "replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    pipeline_io.atomic_write_json(target, {"ok": 2})
            self.assertEqual(json.loads(target.read_text()), {"ok": 1})
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_verify_track_artifacts_detects_mismatch_and_schema_errors(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            pipeline_io.atomic_write_json(root / "song.chords.json", {
                "schema": "chords-v1",
                "song": {"source_sha256": "aaa111"},
                "chords": [],
                "stats": {},
            })
            pipeline_io.atomic_write_json(root / "song.struct.json", {
                "source_sha256": "bbb222",
                "beats": [0.5, 1.0],
            })
            pipeline_io.atomic_write_json(root / "song.voices.json", {
                "schema": "wrong-schema",
                "source_sha256": "aaa111",
                "melody": {},
                "bass": {},
            })
            report = pipeline_io.verify_track_artifacts(root, "song")
            self.assertFalse(report["ok"])
            self.assertEqual(report["files"]["chords"]["status"], "ok")
            self.assertEqual(report["files"]["struct"]["status"], "sha256_mismatch")
            self.assertEqual(report["files"]["voices"]["status"], "schema_error")
            self.assertEqual(len(report["issues"]), 2)

    def test_format_ignores_stale_mismatched_struct_and_honors_no_flags(self):
        fmt = importlib.import_module("02_format")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "song.raw.json"
            pipeline_io.atomic_write_json(raw, {
                "song": {"title": "song", "source_sha256": "new-audio-sha", "duration_sec": 4.0, "engine": "btc-170"},
                "chords": [
                    {"start": 0.0, "end": 2.0, "label": "C:maj"},
                    {"start": 2.0, "end": 4.0, "label": "G:7"},
                ],
            })
            stale_struct = root / "song.struct.json"
            pipeline_io.atomic_write_json(stale_struct, {
                "source_sha256": "old-audio-sha",
                "bpm": 120.0,
                "beats": [0.0, 0.5, 1.0, 1.5],
                "downbeats": [0.0, 2.0],
                "segments": [{"start": 0.0, "end": 4.0, "label": "chorus"}],
            })
            fmt.process(raw, root, beats_file=None, struct_file=stale_struct)
            chords = json.loads((root / "song.chords.json").read_text())
            self.assertNotIn("structure", chords)
            self.assertIsNone(chords["chords"][0]["bar"])

    def test_critical_chords_failure_blocks_downstream_and_exits_nonzero(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / "song.wav"
            audio.write_bytes(b"RIFFdummy-audio-data")
            # Plant a stale raw.json from an earlier run to ensure it is never reused.
            pipeline_io.atomic_write_json(root / "song.raw.json", {
                "song": {"engine": "stale-engine", "source_sha256": "stale"},
                "chords": [{"start": 0.0, "end": 1.0, "label": "C:maj"}],
            })
            calls = []

            def fake_run(label, args):
                calls.append(Path(args[0]).name)
                return Path(args[0]).name != "01_extract.py"

            argv = ["run_all.py", str(audio), "--outdir", tmp, "--audio-model", "--piano-solo"]
            with patch.object(run_all, "run", side_effect=fake_run), patch.object(sys, "argv", argv):
                with self.assertRaises(SystemExit) as ctx:
                    run_all.main()
            self.assertEqual(ctx.exception.code, 2)
            self.assertEqual(calls, ["01_extract.py"])
            manifest = json.loads((root / "song.run.json").read_text())
            self.assertEqual(manifest["schema"], "pipeline-run-v1")
            self.assertEqual(manifest["status"], "failed")
            self.assertEqual(manifest["stages"]["chords"]["status"], "failed")
            self.assertEqual(manifest["stages"]["format"]["status"], "blocked")
            self.assertEqual(manifest["stages"]["player"]["status"], "blocked")

    def test_format_failure_blocks_chord_consumers_and_exits_nonzero(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / "song.wav"
            audio.write_bytes(b"RIFFdummy-audio-data")
            calls = []

            def fake_run(label, args):
                script = Path(args[0]).name
                calls.append(script)
                return script != "02_format.py"

            argv = ["run_all.py", str(audio), "--outdir", tmp, "--audio-model", "--piano-solo"]
            with patch.object(run_all, "run", side_effect=fake_run), patch.object(sys, "argv", argv):
                with self.assertRaises(SystemExit) as ctx:
                    run_all.main()
            self.assertEqual(ctx.exception.code, 2)
            self.assertNotIn("04_map.py", calls)
            self.assertNotIn("08_score.py", calls)
            self.assertNotIn("11_player.py", calls)
            self.assertNotIn("10_bundle.py", calls)
            manifest = json.loads((root / "song.run.json").read_text())
            self.assertEqual(manifest["status"], "failed")
            self.assertEqual(manifest["stages"]["format"]["status"], "failed")
            self.assertEqual(manifest["stages"]["analysis"]["status"], "blocked")

    def test_degraded_structure_passes_no_struct_and_strict_exits_one(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / "song.wav"
            audio.write_bytes(b"RIFFdummy-audio-data")
            fmt_args = []

            def fake_run(label, args):
                script = Path(args[0]).name
                if script == "01b_structure.py":
                    return False
                if script == "02_format.py":
                    fmt_args.extend(args)
                return True

            argv = ["run_all.py", str(audio), "--outdir", tmp, "--audio-model", "--piano-solo", "--strict"]
            with patch.object(run_all, "run", side_effect=fake_run), patch.object(sys, "argv", argv):
                with self.assertRaises(SystemExit) as ctx:
                    run_all.main()
            self.assertEqual(ctx.exception.code, 1)
            self.assertIn("--no-struct", fmt_args)
            self.assertIn("--no-quality", fmt_args)
            manifest = json.loads((root / "song.run.json").read_text())
            self.assertEqual(manifest["status"], "degraded")
            self.assertEqual(manifest["stages"]["structure"]["status"], "degraded")
            self.assertEqual(manifest["stages"]["format"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
