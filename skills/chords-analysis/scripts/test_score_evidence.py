import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from bachi_evidence import run
from score_evidence import compare_harmony, model_candidates, step_motion, symbolic_candidates, voice_residual


def note(midi, start=0., end=1., stem="piano"):
    return {"midi": midi, "start": start, "end": end, "stem": stem}


class ScoreEvidenceTest(unittest.TestCase):
    def test_vocal_pitch_conflict_and_covered_note(self):
        rate = 8000
        t = np.arange(rate) / rate
        wave = .23 * np.sin(t * 2 * np.pi * 440)
        rows = voice_residual(wave, rate, [note(68, 2, 3, "vocals")], origin=2.)
        self.assertEqual([(r["midi"], r["written_midi"]) for r in rows], [(69, [68])])
        self.assertEqual(voice_residual(wave, rate, [note(69, 2, 3, "vocals")], origin=2.), [])
        self.assertEqual(voice_residual(wave * 0, rate, [], origin=2.), [])

    def test_guide_tones_and_monophonic_negative_control(self):
        g7 = [note(43, stem="bass"), note(53), note(59), note(62), note(56, stem="vocals"),
              note(36, stem="drums")]
        self.assertEqual(symbolic_candidates(g7, 0, 1)[0]["label"], "G:7")
        arpeggio = [note(midi, i / 3, (i + 1) / 3) for i, midi in enumerate((48, 52, 55))]
        self.assertEqual(symbolic_candidates(arpeggio, 0, 1), [])

    def test_step_motion_and_repeated_harmony_components(self):
        chord = [{"start": 0., "end": 1., "label": "C:maj/E"}]
        motion = step_motion([note(65, 0., .3), note(64, .3, .6)], chord, 0., 1.)
        self.assertEqual([r["kind"] for r in motion], ["four_to_three"])
        self.assertEqual(step_motion([note(65, 0., .2), note(64, .45, .6)], chord, 0., 1.), [])
        peer = [{"label": "D:maj/A"}]
        relation = compare_harmony(chord, peer, 2)
        self.assertTrue(relation["same_root_and_quality"])
        self.assertFalse(relation["same_root_quality_and_bass"])

    def test_bachi_adapter_excludes_drum_and_rejects_stale_grid(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "take.chords.json"
            path.write_text(json.dumps({"song": {"source_sha256": "test", "duration_sec": 3.2}}))
            structure = root / "take.struct.json"
            structure.write_text(json.dumps({"source_sha256": "test", "beats": [0, .4, .8, 1.2, 1.6],
                                             "downbeats": [0, 1.6, 3.2]}))
            trans = {"source_sha256": "test", "notes": [note(53), note(36, stem="drums")]}
            (root / "take.transcription.json").write_text(json.dumps(trans))
            (root / "inference.py").write_text(
                "import sys\nfrom pathlib import Path\nfrom pretty_midi import PrettyMIDI\n"
                "inp = Path(sys.argv[sys.argv.index('--input') + 1])\n"
                "assert [n.pitch for n in PrettyMIDI(str(inp)).instruments[0].notes] == [53]\n"
                "out = Path(sys.argv[sys.argv.index('--output') + 1])\n"
                "(out / 'notes.txt').write_text('0.00 N_N_N\\n1.00 G_D7_F\\n')\n")
            run(path, root, root, sys.executable)
            rows = model_candidates(path, "test", .4, 3.2, trans)
            self.assertEqual([(r["start"], r["label"]) for r in rows], [(.4, "G:7/F")])
            structure.write_text("{}")
            self.assertEqual(model_candidates(path, "test", .4, 3.2, trans), [])


if __name__ == "__main__":
    unittest.main()
