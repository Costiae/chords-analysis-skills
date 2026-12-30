import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import soundfile as sf

import audio_review_pack as ARP
import harmony as H
import pipeline_io
from score_evidence import symbolic_candidates
from separation import source_id

fmt = importlib.import_module("02_format")


class HarmonyAndReviewPackTest(unittest.TestCase):
    def test_is_relative_key_and_suppresses_spurious_relative_modulation(self):
        self.assertTrue(H.is_relative_key("Bb major", "G minor"))
        self.assertTrue(H.is_relative_key("G minor", "Bb major"))
        self.assertTrue(H.is_relative_key("A minor", "C major"))
        self.assertFalse(H.is_relative_key("C minor", "C# minor"))
        self.assertFalse(H.is_relative_key("G minor", "G major"))

        # Section 1 has Bb/Eb + D:7 -> G:min cadence (relative near-tie), Section 2 is firmly G minor.
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            chords = [
                # Section 1 (0..18s): balanced Bb/Eb with clear D:7 -> G:min cadence
                {"start": 0.0, "end": 2.0, "label": "G:min"},
                {"start": 2.0, "end": 4.0, "label": "F:maj"},
                {"start": 4.0, "end": 6.0, "label": "Bb:maj"},
                {"start": 6.0, "end": 8.0, "label": "Eb:maj"},
                {"start": 8.0, "end": 10.0, "label": "Bb:maj"},
                {"start": 10.0, "end": 12.0, "label": "C:min7"},
                {"start": 12.0, "end": 14.0, "label": "D:7"},
                {"start": 14.0, "end": 16.0, "label": "G:min"},
                {"start": 16.0, "end": 18.0, "label": "D:7"},
                # Section 2 (18..36s): squarely G minor
                {"start": 18.0, "end": 21.0, "label": "G:min"},
                {"start": 21.0, "end": 24.0, "label": "C:min"},
                {"start": 24.0, "end": 27.0, "label": "D:7"},
                {"start": 27.0, "end": 30.0, "label": "G:min"},
                {"start": 30.0, "end": 33.0, "label": "Eb:maj"},
                {"start": 33.0, "end": 36.0, "label": "D:7"},
            ]
            raw = root / "piano.raw.json"
            struct = root / "piano.struct.json"
            pipeline_io.atomic_write_json(raw, {
                "song": {"title": "piano", "source_sha256": "p1", "duration_sec": 36.0, "engine": "btc-170"},
                "chords": chords,
            })
            pipeline_io.atomic_write_json(struct, {
                "source_sha256": "p1", "engine": "allin1", "bpm": 120.0, "meter": 4,
                "beats": [i * 0.5 for i in range(73)],
                "downbeats": [i * 2.0 for i in range(19)],
                "segments": [
                    {"start": 0.0, "end": 18.0, "label": "intro"},
                    {"start": 18.0, "end": 36.0, "label": "solo"},
                ],
            })
            fmt.process(raw, root, beats_file=None, struct_file=struct)
            out = json.loads((root / "piano.chords.json").read_text())
            self.assertEqual(out["song"]["key"], "G minor")
            self.assertEqual(out["song"]["key_changes"], [])

    def test_genuine_semitone_modulation_is_preserved_as_departure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            chords = [
                {"start": 0.0, "end": 4.0, "label": "C:min"},
                {"start": 4.0, "end": 8.0, "label": "F:min7"},
                {"start": 8.0, "end": 12.0, "label": "G:7"},
                {"start": 12.0, "end": 16.0, "label": "C:min"},
                {"start": 16.0, "end": 20.0, "label": "C#:min"},
                {"start": 20.0, "end": 24.0, "label": "F#:min7"},
                {"start": 24.0, "end": 28.0, "label": "G#:7"},
                {"start": 28.0, "end": 32.0, "label": "C#:min"},
            ]
            raw = root / "band.raw.json"
            struct = root / "band.struct.json"
            pipeline_io.atomic_write_json(raw, {
                "song": {"title": "band", "source_sha256": "b1", "duration_sec": 32.0, "engine": "btc-170"},
                "chords": chords,
            })
            pipeline_io.atomic_write_json(struct, {
                "source_sha256": "b1", "engine": "allin1", "bpm": 120.0, "meter": 4,
                "beats": [i * 0.5 for i in range(65)],
                "downbeats": [i * 2.0 for i in range(17)],
                "segments": [
                    {"start": 0.0, "end": 16.0, "label": "chorus"},
                    {"start": 16.0, "end": 32.0, "label": "chorus"},
                ],
            })
            fmt.process(raw, root, beats_file=None, struct_file=struct)
            out = json.loads((root / "band.chords.json").read_text())
            self.assertEqual(len(out["song"]["key_changes"]), 1)
            kc = out["song"]["key_changes"][0]
            self.assertEqual((kc["from"], kc["to"], kc["relation"]), ("C minor", "C# minor", "departure"))

    def test_symbolic_candidates_recognizes_altered_dominant_7sharp5(self):
        notes = [
            {"start": 0.0, "end": 1.0, "midi": 43, "stem": "bass"},   # G2
            {"start": 0.0, "end": 1.0, "midi": 59, "stem": "piano"},  # B3
            {"start": 0.0, "end": 1.0, "midi": 63, "stem": "piano"},  # D#4 / Eb4
            {"start": 0.0, "end": 1.0, "midi": 65, "stem": "piano"},  # F4
        ]
        cands = symbolic_candidates(notes, 0.0, 1.0)
        self.assertTrue(cands)
        self.assertEqual(cands[0]["label"], "G:7#5")

    def test_audio_review_pack_discovers_diverse_disputes_and_slices_clips(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / "clip.wav"
            rate = 11025
            t = np.arange(rate * 8) / rate
            wave = (0.2 * np.sin(2 * np.pi * 261.63 * t) + 0.15 * np.sin(2 * np.pi * 329.63 * t)).astype(np.float32)
            sf.write(audio, wave, rate)
            digest = source_id(audio)

            chords_path = root / "clip.chords.json"
            pipeline_io.atomic_write_json(chords_path, {
                "schema": "chords-v1",
                "song": {"title": "clip", "source_file": str(audio), "source_sha256": digest,
                         "duration_sec": 8.0, "engine": "btc-170+madmom-cnn"},
                "chords": [
                    {"start": 0.0, "end": 2.0, "label": "C:min", "confidence": "conflict", "conflict_share": 1.0},
                    {"start": 2.0, "end": 4.0, "label": "N", "confidence": "conflict", "conflict_share": 1.0},
                    {"start": 4.0, "end": 8.0, "label": "C#:min"},
                ],
                "ensemble": {
                    "engines": ["btc-170", "madmom-cnn"],
                    "intervals": [
                        {"start": 0.0, "end": 2.0, "btc-170": "C:min", "madmom-cnn": "C:maj", "root_agree": True, "agree": False},
                        {"start": 2.0, "end": 4.0, "btc-170": "N", "madmom-cnn": "C:maj", "root_agree": False, "agree": False},
                        {"start": 4.0, "end": 8.0, "btc-170": "C#:min", "madmom-cnn": "C#:min", "root_agree": True, "agree": True},
                    ],
                },
                "stats": {"total_chords": 3, "unique_labels": ["C:min", "N", "C#:min"], "chord_histogram": {}},
            })
            pipeline_io.atomic_write_json(root / "clip.transcription.json", {
                "schema": "transcription-v1", "source_sha256": digest, "stems": {"mix": {"notes": 3}},
                "notes": [
                    {"start": 2.1, "end": 3.5, "midi": 48, "stem": "mix"},
                    {"start": 2.2, "end": 3.5, "midi": 52, "stem": "mix"},
                    {"start": 2.2, "end": 3.5, "midi": 55, "stem": "mix"},
                ],
            })
            pipeline_io.atomic_write_json(root / "clip.localkeys.json", {
                "schema": "localkeys-v1", "source_sha256": digest,
                "breaks": [{"start": 4.0, "end": 8.0, "worst_start": 4.5, "section": "solo",
                            "section_key": "C minor", "alt_key": "C# minor", "worst_coverage": 0.3,
                            "gain": 0.6, "relation": "departure", "alt_reliable": True}],
                "events": [],
            })

            pack_dir = root / "pack"
            pack = ARP.build_review_pack(chords_path, pack_dir, audio=audio, max_spans=5, pad=0.5)
            self.assertEqual(pack["schema"], "audio-review-pack-v1")
            self.assertTrue(pack["audio_fingerprint_verified"])
            kinds = {sp["kind"] for sp in pack["spans"]}
            self.assertEqual(kinds, {"engine_conflict", "no_chord_with_notes", "key_break"})
            for sp in pack["spans"]:
                mix_rel = sp["clips"]["mix"]
                self.assertTrue((pack_dir / mix_rel).is_file())
            # Engine conflict span should have auto-probed Eb vs E on the original mix!
            conflict_sp = next(sp for sp in pack["spans"] if sp["kind"] == "engine_conflict")
            self.assertIsNotNone(conflict_sp["original_mix_probe"])
            self.assertTrue((pack_dir / "review-pack.md").is_file())


if __name__ == "__main__":
    unittest.main()
