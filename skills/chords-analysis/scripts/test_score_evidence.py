import unittest

import numpy as np

from score_evidence import compare_harmony, step_motion, symbolic_candidates, voice_residual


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

if __name__ == "__main__":
    unittest.main()
