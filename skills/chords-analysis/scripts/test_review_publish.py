import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cross_verify import context_hypotheses
from review_benchmark import run as run_benchmark
from review_eval import evaluate
from review_publish import copy_reference, project
from review_server import edit_manifest
from separation import source_id


class ReviewPublishTest(unittest.TestCase):
    def test_automatic_review_recovers_masked_chords_without_filling_controls(self):
        with TemporaryDirectory() as folder:
            run_benchmark(Path(folder))
            results = json.loads((Path(folder) / "results.json").read_text())
        totals = results["total"]
        self.assertGreater(totals["recovered_missing_seconds"], 0)
        self.assertEqual(totals["broken_seconds"], 0)
        self.assertEqual(totals["false_fill_seconds"], 0)

    def test_reference_evaluation_counts_harmful_edits(self):
        def chord(label):
            return [{"start": 2., "end": 3., "label": label}]
        result = evaluate(chord("N"), chord("N"), chord("C:maj"))
        self.assertEqual(result["broken_seconds"], 1)
        self.assertEqual(result["false_fill_seconds"], 1)

    def test_browser_decision_round_trip(self):
        proposal = {"id": "annotated", "label": "Ab:maj", "status": "apply"}
        spec = {"tracks": [{"slug": "piano", "cases": [proposal]}]}
        with self.assertRaises(ValueError):
            edit_manifest(spec, [["piano/annotated", "keep"], ["piano/missing", "apply"]])
        self.assertEqual(proposal["status"], "apply")
        edit_manifest(spec, [["piano/annotated", "keep"]])
        self.assertEqual(proposal["status"], "keep")

    def test_external_midi_is_serializable_on_recording_clock(self):
        import pretty_midi

        with TemporaryDirectory() as folder:
            folder = Path(folder)
            output = folder / "output"
            output.mkdir()
            src = folder / "comparison.mid"
            midi = pretty_midi.PrettyMIDI()
            instrument = pretty_midi.Instrument(0)
            instrument.notes.append(pretty_midi.Note(80, 60, .25, .75))
            midi.instruments.append(instrument)
            midi.write(str(src))
            reference = copy_reference(output, folder, {
                "midi": src.name, "midi_sha256": source_id(src), "start": 50.,
            })
            note, = json.loads(json.dumps(reference))["notes"]
            self.assertAlmostEqual(note["start"], 50.25, places=2)
            self.assertEqual(note["midi"], 60)

    def test_projection_splits_only_selected_interval_and_can_be_reverted(self):
        base = {"song": {"duration_sec": 5}, "chords": [
            {"start": 0, "end": 2, "label": "N", "section": "A", "confidence": "conflict"},
            {"start": 2, "end": 5, "label": "C:min", "section": "B"},
        ]}
        decisions = [
            {"id": "candidate", "start": .5, "end": 1.5, "status": "apply", "label": "Ab:maj"},
            {"id": "undecided", "start": 2, "end": 3, "status": "unresolved", "label": "G:7"},
        ]
        beats = [0, .5, 1, 1.5, 2]
        draft = project(base, decisions, beats, [0, 2], {"id": "draft"})
        self.assertEqual([(c["start"], c["end"], c["label"]) for c in draft["chords"]],
                         [(0, .5, "N"), (.5, 1.5, "Ab:maj"), (1.5, 2, "N"), (2, 5, "C:min")])
        self.assertEqual(draft["chords"][1]["beat"], 2)
        self.assertEqual(draft["chords"][1]["confidence"], "review-draft")
        self.assertIsNone(draft["chords"][1]["bass_pc"])
        self.assertEqual(draft["stats"]["chord_histogram"], {"C:min": 3, "N": 1, "Ab:maj": 1})
        self.assertEqual(project(base, [], beats, [0, 2], {"id": "undo"})["chords"], base["chords"])

    def test_dominant_and_substitute_share_guide_tones(self):
        chords = [
            {"start": 0., "end": 1., "label": "D:min7"},
            {"start": 1., "end": 2., "label": "N"},
            {"start": 2., "end": 3., "label": "C:maj"},
        ]
        continuation, dominant = context_hypotheses(
            chords, 1., 2., {"mix": [{"midi": 59}, {"midi": 65}]})
        self.assertEqual(continuation["label"], "D:min7")
        self.assertEqual(dominant["alternative_labels"], ["G:7", "Db:7"])
        self.assertEqual(dominant["observed_guide_candidates"], ["B", "F"])


if __name__ == "__main__":
    unittest.main()
