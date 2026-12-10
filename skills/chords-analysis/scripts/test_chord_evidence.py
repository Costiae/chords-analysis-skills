import importlib
import unittest


extract = importlib.import_module("01_extract")
format_chords = importlib.import_module("02_format")


def chord(start, end, label):
    return {"start": start, "end": end, "label": label}


class ChordEvidenceTest(unittest.TestCase):
    def test_root_agreement_distinguishes_modes_and_keeps_short_votes(self):
        evidence = extract.build_ensemble_intervals({
            "rich": [chord(0, 1, "Db:maj7"), chord(1, 2, "C:min")],
            "triad": [chord(0, 1, "C#:maj"), chord(1, 1.04, "G:maj"), chord(1.04, 2, "C:maj")],
        })
        self.assertEqual(evidence["compared_seconds"], 2)
        self.assertEqual(evidence["root_agreement"], 0.98)
        self.assertEqual(evidence["agreement"], 0.5)
        self.assertEqual(evidence["root_conflict_seconds"], 0.04)
        self.assertEqual(evidence["quality_conflict_seconds"], 0.96)

    def test_smoothing_keeps_time_and_unresolved_transitions(self):
        source = [chord(0, 1, "F:min"), chord(1, 1.1, "G:min"), chord(1.1, 2, "F:min"),
                  chord(2, 2.1, "C:7"), chord(2.1, 3, "Db:maj")]
        self.assertEqual(format_chords.merge_short(source),
                         [chord(0, 2, "F:min"), chord(2, 2.1, "C:7"), chord(2.1, 3, "Db:maj")])
        self.assertEqual(source[0]["end"], 1)
