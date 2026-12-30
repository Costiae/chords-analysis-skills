import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import analysis_edits as AE
import pipeline_io


class AnalysisEditsTest(unittest.TestCase):
    def _seed_track(self, root: Path, *, with_timeline_edit: bool = False):
        digest = "deadbeef12345678"
        chords = {
            "schema": "chords-v1",
            "song": {
                "title": "track",
                "source_sha256": digest,
                "duration_sec": 6.0,
                "engine": "btc-170",
                "key": "C major",
                "tempo_bpm": 120.0,
                "meter": 4,
            },
            "chords": [
                {"start": 0.0, "end": 2.0, "label": "C:maj", "bar": 1, "beat": 1,
                 "section": "chorus", "key_context": "C major", "bass_pc": 0, "bass_share": 1.0, "meter": [4, 4]},
                {"start": 2.0, "end": 4.0, "label": "F:maj", "bar": 2, "beat": 1,
                 "section": "chorus", "key_context": "C major", "bass_pc": 5, "bass_share": 1.0, "meter": [4, 4]},
                {"start": 4.0, "end": 6.0, "label": "G:7", "bar": 3, "beat": 1,
                 "section": "chorus", "key_context": "C major", "bass_pc": 7, "bass_share": 1.0, "meter": [4, 4]},
            ],
            "stats": {"total_chords": 3, "unique_labels": ["C:maj", "F:maj", "G:7"],
                      "chord_histogram": {"C:maj": 2.0, "F:maj": 2.0, "G:7": 2.0}},
            "structure": {
                "engine": "allin1", "bpm": 120.0, "meter": 4,
                "meter_map": [{"bar": 1, "time": 0.0, "numerator": 4, "denominator": 4, "source": "beat_tracking"}],
                "downbeats": 4,
                "segments": [{"start": 0.0, "end": 6.0, "label": "chorus", "key": "C major", "key_source": "estimated"}],
            },
            "voices": {"melody_source": "vocals", "melody_notes": 1, "bass_notes": 3, "bass_inversions": 0},
            "transcription": {"engine": "basic-pitch", "status": "review-draft", "notes_total": 5,
                              "stems": {"bass": 3, "vocals": 1, "piano": 1}},
        }
        if with_timeline_edit:
            chords["timeline_edit"] = {"revision": "abcdef012345", "source_sha256": digest}
        struct = {
            "source_sha256": digest, "engine": "allin1", "bpm": 120.0, "meter": 4,
            "meter_map": [{"bar": 1, "time": 0.0, "numerator": 4, "denominator": 4, "source": "beat_tracking"}],
            "beats": [i * 0.5 for i in range(13)],
            "downbeats": [0.0, 2.0, 4.0, 6.0],
            "segments": [{"start": 0.0, "end": 6.0, "label": "chorus"}],
        }
        voices = {
            "schema": "voices-v1", "source_sha256": digest, "stem_model": "htdemucs",
            "melody": {"source": "vocals", "notes": [{"start": 0.5, "end": 1.0, "midi": 59, "name": "B3"}]},
            "bass": {"source": "bass", "method": "basic-pitch", "notes": [
                {"start": 0.0, "end": 1.9, "midi": 36, "name": "C2", "amp": 0.7},
                {"start": 2.0, "end": 3.9, "midi": 41, "name": "F2", "amp": 0.7},
                {"start": 4.0, "end": 5.9, "midi": 43, "name": "G2", "amp": 0.7},
            ]},
        }
        trans = {
            "schema": "transcription-v1", "source_sha256": digest, "engine": "basic-pitch",
            "stems": {"bass": {"notes": 3}, "vocals": {"notes": 1}, "piano": {"notes": 1}},
            "notes": [
                {"start": 0.0, "end": 1.9, "midi": 36, "stem": "bass", "amp": 0.7},
                {"start": 0.5, "end": 1.0, "midi": 59, "stem": "vocals", "amp": 0.6},
                {"start": 1.2, "end": 1.5, "midi": 96, "stem": "piano", "amp": 0.3},
                {"start": 2.0, "end": 3.9, "midi": 41, "stem": "bass", "amp": 0.7},
                {"start": 4.0, "end": 5.9, "midi": 43, "stem": "bass", "amp": 0.7},
            ],
        }
        pipeline_io.atomic_write_json(root / "track.chords.json", chords)
        pipeline_io.atomic_write_json(root / "track.struct.json", struct)
        pipeline_io.atomic_write_json(root / "track.voices.json", voices)
        pipeline_io.atomic_write_json(root / "track.transcription.json", trans)
        return root / "track.chords.json", digest

    def test_note_edit_cascades_to_voices_bass_inversions_and_restores(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            chords_path, digest = self._seed_track(root)
            patch = {
                "schema": "note-edits-v1",
                "source_sha256": digest,
                "edits": [
                    {"op": "replace", "stem": "bass", "start": 0.0, "old_midi": 36, "midi": 40},   # C2 -> E2
                    {"op": "replace", "stem": "vocals", "start": 0.5, "old_midi": 59, "midi": 60}, # B3 -> C4
                    {"op": "delete", "stem": "piano", "start": 1.2, "old_midi": 96},
                ],
            }
            history = AE.publish_note_edits(chords_path, patch, lang="en", render=False)
            self.assertTrue((history / "edit.json").is_file())

            chords = json.loads(chords_path.read_text())
            self.assertEqual(chords["chords"][0]["label"], "C:maj/E")
            self.assertEqual(chords["chords"][0]["bass_pc"], 4)
            self.assertEqual(chords["voices"]["bass_inversions"], 1)
            self.assertEqual(chords["transcription"]["notes_total"], 4)
            self.assertIn("C:maj/E", (root / "track.lab").read_text())

            voices = json.loads((root / "track.voices.json").read_text())
            self.assertEqual(voices["bass"]["notes"][0]["midi"], 40)
            self.assertEqual(voices["melody"]["notes"][0]["midi"], 60)

            check = pipeline_io.verify_track_artifacts(root, "track")
            self.assertTrue(check["ok"], check["issues"])

            # Restore previous revision cleanly
            AE._restore_from_history(chords_path, AE.NOTE_HISTORY_DIR, "note_edit")
            restored = json.loads(chords_path.read_text())
            self.assertEqual(restored["chords"][0]["label"], "C:maj")
            restored_voices = json.loads((root / "track.voices.json").read_text())
            self.assertEqual(restored_voices["melody"]["notes"][0]["midi"], 59)

    def test_meter_edit_reprojects_bars_preserves_manual_chords_and_restores(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            chords_path, digest = self._seed_track(root, with_timeline_edit=True)
            patch = {
                "schema": "meter-edits-v1",
                "source_sha256": digest,
                "downbeats": [0.0, 1.5, 3.0, 4.5, 6.0],
                "changes": [{"bar": 1, "numerator": 3, "denominator": 4}],
            }
            history = AE.publish_meter_edits(chords_path, patch, lang="en", render=False)
            self.assertTrue((history / "edit.json").is_file())

            struct = json.loads((root / "track.struct.json").read_text())
            self.assertEqual(struct["meter"], 3)
            self.assertEqual(struct["bpm"], 120.0)
            self.assertEqual(len(struct["beats"]), 13)  # 4 bars * 3 beats + final downbeat

            chords = json.loads(chords_path.read_text())
            # Chord at 2.0s now sits in bar 2 beat 2 of 3/4, chord at 4.0s sits in bar 3 beat 3
            self.assertEqual((chords["chords"][1]["bar"], chords["chords"][1]["beat"]), (2, 2))
            self.assertEqual((chords["chords"][2]["bar"], chords["chords"][2]["beat"]), (3, 3))
            self.assertEqual(chords["chords"][0]["meter"], [3, 4])
            # Manual timeline_edit metadata & labels preserved
            self.assertEqual(chords["timeline_edit"]["revision"], "abcdef012345")
            self.assertEqual([c["label"] for c in chords["chords"]], ["C:maj", "F:maj", "G:7"])

            check = pipeline_io.verify_track_artifacts(root, "track")
            self.assertTrue(check["ok"], check["issues"])

            AE._restore_from_history(chords_path, AE.METER_HISTORY_DIR, "meter_edit")
            restored_struct = json.loads((root / "track.struct.json").read_text())
            self.assertEqual(restored_struct["meter"], 4)


if __name__ == "__main__":
    unittest.main()
