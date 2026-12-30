import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

import chord_consistency as CC
import engines


def _bar_feat(bar_num, start, end, harm, bass, oct_vec=None, n_beats=3, rms=1.0, temp=None):
    beat_edges = [round(start + (end - start) * k / n_beats, 3) for k in range(n_beats + 1)]
    hv = CC._centered_unit(np.asarray(harm, dtype=np.float64), block=12)
    bv = CC._centered_unit(np.asarray(bass, dtype=np.float64), block=12)
    if temp is None:
        tv = CC._centered_unit(np.tile(np.asarray(harm, dtype=np.float64), n_beats), block=12)
    else:
        tv = CC._centered_unit(np.asarray(temp, dtype=np.float64), block=12)
    if oct_vec is None:
        ov = CC._centered_unit(np.tile(np.asarray(harm, dtype=np.float64), 6), block=72)
    else:
        ov = CC._centered_unit(np.asarray(oct_vec, dtype=np.float64), block=72)
    return {
        "bar": bar_num,
        "start": start,
        "end": end,
        "beat_edges": beat_edges,
        "n_beats": n_beats,
        "harm_vec": hv,
        "bass_vec": bv,
        "temp_vec": tv,
        "oct_vec": ov,
        "rms": rms,
    }


class ChordConsistencyTest(unittest.TestCase):
    def test_viterbi_smooth_absorbs_single_frame_flicker_but_keeps_real_change(self):
        # 10 frames of class 1 with a weak 1-frame dip to class 2 at t=4, then genuine switch to class 3 at t=7
        lp = np.full((12, 4), -4.0, dtype=np.float64)
        lp[:7, 1] = -0.1
        lp[4, 1] = -0.9
        lp[4, 2] = -0.5  # 1-frame margin only 0.4 < switch_penalty 2.0
        lp[7:, 3] = -0.1
        smoothed = engines._viterbi_smooth(lp, switch_penalty=2.0)
        self.assertTrue(np.all(smoothed[:7] == 1))
        self.assertTrue(np.all(smoothed[7:] == 3))
        # switch_penalty=0 reproduces raw argmax
        raw = engines._viterbi_smooth(lp, switch_penalty=0.0)
        self.assertEqual(int(raw[4]), 2)

    def test_decode_btc_frames_normalizes_bare_major_and_clamps_duration(self):
        idx_map = {0: "A#", 1: "C:min7", 2: "N"}
        out = engines._decode_btc_frames([2, 0, 0, 1, 1], idx_map, frame_sec=0.5, duration=2.3)
        self.assertEqual(out, [
            {"start": 0.0, "end": 0.5, "label": "N"},
            {"start": 0.5, "end": 1.5, "label": "A#:maj"},
            {"start": 1.5, "end": 2.3, "label": "C:min7"},
        ])

    def test_assign_bar_beat_snaps_early_downbeat_onset_without_shifting_midbar(self):
        downbeats = [2.15, 3.65, 5.15, 6.65]
        beats = [2.15, 2.65, 3.15, 3.65, 4.15, 4.65, 5.15, 5.65, 6.15, 6.65]
        meter_map = [{"bar": 1, "time": 2.15, "numerator": 3, "denominator": 4, "source": "beat_tracking"}]

        # Starts 50ms before bar 2 downbeat (3.65) and spans 95% inside bar 2 -> snaps to (2, 1)
        self.assertEqual(CC.assign_bar_beat(3.60, 5.10, downbeats, beats, meter_map), (2, 1, [3, 4]))
        # Starts on beat 2 of bar 2 (far from next downbeat) -> stays (2, 2)
        self.assertEqual(CC.assign_bar_beat(4.15, 5.15, downbeats, beats, meter_map), (2, 2, [3, 4]))
        # Short chord before bar 2 whose duration stays entirely before bar 2 -> stays (1, 3)
        self.assertEqual(CC.assign_bar_beat(3.55, 3.64, downbeats, beats, meter_map), (1, 3, [3, 4]))

    def test_cluster_repeat_bars_protects_bass_reharmonization_and_silence(self):
        # C major upper triad [C, E, G]
        c_upper = [1, 0, 0, 0, 1, 0, 0, 1, 0, 0, 0, 0]
        c_bass = [1, 0, 0, 0, 0, 0, 0, 0.3, 0, 0, 0, 0]
        a_bass = [0, 0, 0, 0, 0.3, 0, 0, 0, 0, 1, 0, 0]  # Reharmonized with A in bass (Am7)!
        f_full = [1, 0, 0, 0, 0, 1, 0, 0, 0, 1, 0, 0]

        bars = [
            _bar_feat(1, 0.0, 2.0, c_upper, c_bass, rms=1.0),
            _bar_feat(2, 2.0, 4.0, f_full, f_full, rms=1.0),
            _bar_feat(3, 4.0, 6.0, c_upper, c_bass, rms=1.0),     # True repeat of bar 1
            _bar_feat(4, 6.0, 8.0, c_upper, a_bass, rms=1.0),     # Reharmonized (A bass) -> MUST NOT merge!
            _bar_feat(5, 8.0, 10.0, c_upper, c_bass, rms=0.01),   # Silent -> MUST NOT merge!
            _bar_feat(6, 10.0, 12.0, c_upper, c_bass, n_beats=4, rms=1.0),  # Different meter -> MUST NOT merge!
        ]
        groups = CC.cluster_repeat_bars(bars)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["bars"], [1, 3])

    def test_cluster_keeps_distinct_chords_sharing_bass_separate(self):
        # Two tight pairs sharing a D bass: [1, 3] = Bb/D (D, F, Bb), [2, 4] = D7 (D, F#, A, C)
        d_bass = [0, 0, 1, 0, 0, 0, 0, 0.2, 0, 0, 0, 0]
        bb_d = [0, 0, 1, 0, 0, 0.8, 0, 0, 0, 0, 0.9, 0]
        d7 = [0.6, 0, 1, 0, 0, 0, 0.8, 0, 0, 0.7, 0, 0]
        bars = [
            _bar_feat(1, 0.0, 2.0, bb_d, d_bass),
            _bar_feat(2, 2.0, 4.0, d7, d_bass),
            _bar_feat(3, 4.0, 6.0, bb_d, d_bass),
            _bar_feat(4, 6.0, 8.0, d7, d_bass),
        ]
        groups = CC.cluster_repeat_bars(bars)
        self.assertEqual([g["bars"] for g in groups], [[1, 3], [2, 4]])

    def test_reconcile_repeat_bars_fixes_conflicted_outlier_and_preserves_subbar_rhythm(self):
        # Two identical 3-beat bars (m1 and m5) with 2-chord harmonic rhythm: beat 1 Bb:maj, beats 2-3 Eb:maj
        # Bar 1 has a conflicted BTC error on beat 1 (D:min instead of Bb:maj), while madmom says Bb:maj on both.
        v1 = [0, 0, 1, 1, 0, 1, 0, 1, 0, 0, 1, 0]
        bars = [
            _bar_feat(1, 0.0, 3.0, v1, v1, n_beats=3),
            _bar_feat(5, 6.0, 9.0, v1, v1, n_beats=3),
        ]
        chords = [
            {"start": 0.0, "end": 1.0, "label": "D:min"},
            {"start": 1.0, "end": 3.0, "label": "Eb:maj"},
            {"start": 3.0, "end": 6.0, "label": "G:min"},
            {"start": 6.0, "end": 7.0, "label": "Bb:maj"},
            {"start": 7.0, "end": 9.0, "label": "Eb:maj"},
        ]
        ensemble = {
            "engines": ["btc-170", "madmom-cnn"],
            "intervals": [
                {"start": 0.0, "end": 1.0, "btc-170": "D:min", "madmom-cnn": "A#:maj", "root_agree": False, "agree": False},
                {"start": 1.0, "end": 3.0, "btc-170": "Eb:maj", "madmom-cnn": "D#:maj", "root_agree": True, "agree": True},
                {"start": 3.0, "end": 6.0, "btc-170": "G:min", "madmom-cnn": "G:min", "root_agree": True, "agree": True},
                {"start": 6.0, "end": 7.0, "btc-170": "Bb:maj", "madmom-cnn": "A#:maj", "root_agree": True, "agree": True},
                {"start": 7.0, "end": 9.0, "btc-170": "Eb:maj", "madmom-cnn": "D#:maj", "root_agree": True, "agree": True},
            ],
        }
        updated, report = CC.reconcile_repeat_bars(chords, bars, ensemble)
        self.assertEqual([c["label"] for c in updated], ["Bb:maj", "Eb:maj", "G:min", "Bb:maj", "Eb:maj"])
        self.assertEqual(updated[0]["repeat_adjusted_from"], "D:min")
        self.assertEqual(updated[0]["repeat_group"], "R1")
        self.assertEqual(report["bars_adjusted"], 1)
        self.assertEqual(report["post_agreement"], 1.0)
        self.assertEqual(report["repeat_groups"][0]["consensus"], ["Bb:maj", "Eb:maj"])
        self.assertEqual(report["remaining_conflicts"], [])

    def test_reconcile_records_remaining_conflict_on_even_tie(self):
        v1 = [1, 0, 0, 0, 1, 0, 0, 1, 0, 0, 0, 0]
        bars = [
            _bar_feat(1, 0.0, 2.0, v1, v1, n_beats=2),
            _bar_feat(3, 4.0, 6.0, v1, v1, n_beats=2),
        ]
        chords = [
            {"start": 0.0, "end": 2.0, "label": "C:maj"},
            {"start": 2.0, "end": 4.0, "label": "F:maj"},
            {"start": 4.0, "end": 6.0, "label": "A:min"},
        ]
        # No ensemble -> 50/50 exact tie -> must NOT silently pick an arbitrary winner
        updated, report = CC.reconcile_repeat_bars(chords, bars, ensemble=None)
        self.assertEqual([c["label"] for c in updated], ["C:maj", "F:maj", "A:min"])
        self.assertEqual(report["bars_adjusted"], 0)
        self.assertEqual(len(report["remaining_conflicts"]), 2)

    def test_format_and_map_integrate_repeat_consistency_metadata(self):
        fmt = importlib.import_module("02_format")
        v1 = [0, 0, 1, 0, 0, 1, 0, 1, 0, 0, 1, 0]
        fake_bars = [
            _bar_feat(1, 0.0, 2.0, v1, v1, n_beats=2),
            _bar_feat(2, 2.0, 4.0, [1, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 0], [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0], n_beats=2),
            _bar_feat(3, 4.0, 6.0, v1, v1, n_beats=2),
        ]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_audio = root / "song.wav"
            fake_audio.write_bytes(b"RIFF")
            raw = root / "song.raw.json"
            raw.write_text(json.dumps({
                "schema": "chords-raw-v1",
                "song": {"title": "song", "source_file": str(fake_audio), "source_sha256": "abc", "duration_sec": 6.0,
                         "engine": "btc-170+madmom-cnn"},
                "chords": [
                    {"start": 0.0, "end": 2.0, "label": "D:min"},
                    {"start": 2.0, "end": 4.0, "label": "C:min"},
                    {"start": 4.0, "end": 6.0, "label": "A#:maj"},
                ],
                "ensemble": {
                    "engines": ["btc-170", "madmom-cnn"],
                    "intervals": [
                        {"start": 0.0, "end": 2.0, "btc-170": "D:min", "madmom-cnn": "A#:maj", "root_agree": False, "agree": False},
                        {"start": 2.0, "end": 4.0, "btc-170": "C:min", "madmom-cnn": "C:min", "root_agree": True, "agree": True},
                        {"start": 4.0, "end": 6.0, "btc-170": "A#:maj", "madmom-cnn": "A#:maj", "root_agree": True, "agree": True},
                    ],
                },
            }))
            struct = root / "song.struct.json"
            struct.write_text(json.dumps({
                "schema": "struct-v1",
                "source_sha256": "abc",
                "bpm": 60.0, "meter": 2,
                "downbeats": [0.0, 2.0, 4.0],
                "beats": [0.0, 1.0, 2.0, 3.0, 4.0, 5.0],
                "segments": [{"start": 0.0, "end": 6.0, "label": "intro"}],
            }))
            with patch.object(CC, "extract_bar_features", return_value=fake_bars):
                fmt.process(raw, root, None, struct)
            out_doc = json.loads((root / "song.chords.json").read_text())
            self.assertEqual([c["label"] for c in out_doc["chords"]], ["Bb:maj", "C:min", "Bb:maj"])
            self.assertNotIn("confidence", out_doc["chords"][0])  # now agrees with madmom-cnn!
            self.assertEqual(out_doc["chords"][0]["repeat_adjusted_from"], "D:min")
            self.assertEqual(out_doc["repeat_consistency"]["bars_adjusted"], 1)
            self.assertEqual(out_doc["repeat_consistency"]["post_agreement"], 1.0)


if __name__ == "__main__":
    unittest.main()
