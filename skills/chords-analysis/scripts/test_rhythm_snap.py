import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from motif_rhythm import refine_motif_releases, refine_motifs
from performance_midi import read_piano_pedal, write_note_midi, write_performance_edits
from rhythm_snap import measured_beats, refine_pedal_releases, snap_notes
from score_grid import Grid


def note(start, end, pitch):
    return {"start": start, "end": end, "midi": pitch, "stem": "piano", "velocity": .7}


class RhythmSnapTest(unittest.TestCase):
    def setUp(self):
        self.beats = [0, .5, 1, 1.5, 2.1, 2.7, 3.3]
        self.grid = Grid([0, 1.5, 3.3], 3, 3.3, beats=self.beats)

    def test_recurring_late_offbeats_follow_local_tempo_and_keep_straight_beat(self):
        notes = [note(.345, .47, 60), note(.351, .48, 64), note(.846, .99, 62),
                 note(1.256, 1.42, 65), note(1.919, 2.06, 67)]
        attacks = [(t, .96) for t in (.341, .838, 1.252, 1.907)]
        revised, triplets, changes = snap_notes(notes, self.grid, attacks)
        self.assertEqual(triplets, [0, .5, 1.5])
        for item, target in zip(revised, (1/3, 1/3, 5/6, 1.25, 1.9)):
            self.assertAlmostEqual(item["start"], target)
        self.assertEqual([item["end"] for item in revised], [item["end"] for item in notes])
        self.assertEqual(len(changes), 5)

    def test_one_chord_cannot_vote_for_swing_and_a_rolled_chord_keeps_its_order(self):
        notes = [note(.347, .46, pitch) for pitch in (60, 64, 67, 71)]
        notes += [note(.74, .9, 60), note(.766, .92, 64)]
        revised, triplets, changes = snap_notes(notes, self.grid, [(t, .96) for t in (.344, .75)])
        self.assertEqual((revised, triplets, changes), (notes, [], []))

    def test_a_complete_triplet_can_be_confirmed_without_a_repeating_pattern(self):
        notes = [note(.168, .28, 60), note(.337, .48, 64)]
        revised, triplets, _ = snap_notes(notes, self.grid, [(.166, .99), (.335, .98)])
        self.assertEqual(triplets, [0])
        self.assertAlmostEqual(revised[0]["start"], 1/6)
        self.assertAlmostEqual(revised[1]["start"], 1/3)

    def test_an_isolated_attack_between_straight_and_triplet_slots_is_preserved(self):
        notes = [note(.353, .46, 60)]
        self.assertEqual(snap_notes(notes, self.grid, [(.352, .99)]), (notes, [], []))

    def test_neither_a_guessed_grid_nor_a_weak_attack_moves_a_note(self):
        notes = [note(.258, .4, 60)]
        guesses = Grid([0, 1.5], 3, 1.5)
        self.assertEqual(snap_notes(notes, guesses, [(.251, 1)]), (notes, [], []))
        self.assertEqual(snap_notes(notes, self.grid, [(.251, .75)]), (notes, [], []))

    def test_same_pitch_snapping_preserves_previous_release(self):
        notes = [note(.4, .505, 60), note(.515, .65, 60)]
        self.assertEqual(snap_notes(notes, self.grid, [(.51, .95)]), (notes, [], []))

    def test_pedal_damping_requires_a_new_chord_and_a_cluster_of_carried_notes(self):
        held = [note(.5, 1.63, pitch) for pitch in (48, 50, 52)]
        notes = held + [note(1.503, 1.72, 51), note(1.51, 1.8, 55)]
        pedals = [{"stem": "piano", "start": .35, "end": 1.62}]
        attacks = [(1.5, .99)]
        revised, _, changes = snap_notes(notes, self.grid, attacks, pedals)
        self.assertEqual([n["end"] for n in revised[:3]], [1.63, 1.5, 1.63])
        self.assertEqual([c["pedal_up"] for c in changes if c["field"] == "end"], [1.62])
        without_pedal, _, _ = snap_notes(notes, self.grid, attacks)
        scalar_attack, _, _ = snap_notes(notes[:-1], self.grid, attacks, pedals)
        self.assertEqual(without_pedal[:3], held)
        self.assertEqual(scalar_attack[:3], held)

    def test_pedal_tail_inside_a_bar_uses_an_independently_supported_cutoff(self):
        held = [note(.025, 1.43, pitch) for pitch in (60, 62, 65)]
        notes = held + [note(.5, .9, 64)]
        reference = [note(.03, .492, 62), note(.03, .37, 65)]
        pedals = [{"stem": "piano", "start": .09, "end": 1.44}]
        edits = refine_pedal_releases(notes, self.grid, [(.50, .99)], pedals, reference)
        self.assertEqual([(e["midi"], e["to"]) for e in edits], [(62, .5)])
        self.assertEqual(refine_pedal_releases(notes, self.grid, [(.50, .99)], [], reference), [])

    def test_refinement_retains_a_five_note_voicing_with_one_second(self):
        held = [note(.025, 1.43, pitch) for pitch in (60, 64, 67)]
        notes = held + [note(.5, .9, 69), note(.5, .9, 74)]
        reference = [note(.03, .492, pitch) for pitch in (60, 64, 67)]
        pedals = [{"stem": "piano", "start": .09, "end": 1.44}]
        self.assertEqual(refine_pedal_releases(notes, self.grid, [(.5, .99)], pedals, reference), [])

    def test_refinement_keeps_a_new_cluster_played_as_one_attack(self):
        held = [note(.025, 1.43, pitch) for pitch in (60, 65, 72)]
        notes = held + [note(.5, .9, pitch) for pitch in (67, 69, 71)]
        reference = [note(.03, .492, pitch) for pitch in (60, 65, 72)]
        pedals = [{"stem": "piano", "start": .09, "end": 1.44}]
        # The new 67–69–71 chord survives. The carried 65 and 72 can explain
        # separate stacks that use both the old and new onsets.
        self.assertEqual({e["midi"] for e in refine_pedal_releases(
            notes, self.grid, [(.5, .99)], pedals, reference)}, {65, 72})

    def test_releasing_a_note_preserves_midi_attacks_and_pedal_control(self):
        from pretty_midi import PrettyMIDI

        notes = [note(.1, 1.14, 60), note(.5, .85, 72)]
        pedals = [{"stem": "piano", "start": .15, "end": 1.15}]
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "raw.mid"
            edited = Path(tmp) / "edited.mid"
            write_note_midi(source, notes, self.grid, {}, pedals=pedals)
            write_performance_edits(source, edited, [{"midi": 60, "note_start": .1, "to": .5}], 0)
            first, = PrettyMIDI(str(source)).instruments
            second, = PrettyMIDI(str(edited)).instruments
            self.assertEqual(read_piano_pedal(source, "piano", 0), read_piano_pedal(edited, "piano", 0))
        self.assertEqual(sorted((n.pitch, n.start, n.velocity) for n in first.notes),
                         sorted((n.pitch, n.start, n.velocity) for n in second.notes))
        self.assertAlmostEqual(next(n.end for n in second.notes if n.pitch == 60), .5, places=3)
        self.assertEqual(next(n.end for n in second.notes if n.pitch == 72),
                         next(n.end for n in first.notes if n.pitch == 72))

    def test_distant_transposed_motif_checks_the_local_beat_against_surrounding_attacks(self):
        grid = Grid([0, 1.5, 3, 4.5, 6], 3, 6,
                    beats=[0, .5, 1, 1.5, 2, 2.5, 3, 3.5, 4, 4.5, 5.05, 5.5, 6],
                    reviewed_triplet_beats=[0])
        first = [0, .33, .5, 1, 1.5]
        second = [4.5, 4.83, 5.0, 5.5, 6.0]
        pitches = [74, 75, 74, 72, 70]
        notes = [note(t, t + .21, p) for t, p in zip(first, pitches)]
        notes += [note(t, t + .21 + (.5 if i == 0 else 0), p + 2)
                  for i, (t, p) in enumerate(zip(second, pitches))]
        attacks = [(t, .95) for t in first + second]
        revised, triplets, edits, report = refine_motifs(notes, grid, measured_beats(grid), attacks)
        self.assertEqual(triplets, {0, 9})
        self.assertEqual([(e["midi"], e["motif_attacks"]) for e in edits], [(77, [.33])])
        self.assertEqual(report["matched_attack_pairs"], 5)
        self.assertEqual((report["onset_differences_before"], report["onset_differences"]), (1, 0))
        self.assertTrue(report["differences"][0]["release_difference"])
        self.assertEqual([n["end"] for n in notes], [n["end"] for n in revised])
        again, _, second_edits, report = refine_motifs(
            revised, grid, measured_beats(grid), attacks, triplets)
        self.assertEqual((again, second_edits), (revised, []))
        self.assertEqual((report["matched_attack_pairs"], report["onset_differences"]), (5, 0))

        variant = [4.5, 4.76, *second[2:]]
        notes[6] = {**notes[6], "start": variant[1]}
        revised, triplets, edits, report = refine_motifs(
            notes, grid, measured_beats(grid), [(t, .95) for t in first + variant])
        self.assertEqual((revised, triplets, edits), (notes, set(), []))
        self.assertEqual(report["onset_differences"], 1)

        # The middle note can differ under the same four pitch anchors.
        notes[6] = {**notes[6], "start": second[1]}
        notes[7] = {**notes[7], "midi": 79}
        revised, triplets, edits, report = refine_motifs(notes, grid, measured_beats(grid), attacks)
        self.assertEqual((revised, triplets, edits), (notes, set(), []))
        self.assertEqual(report["pitch_variations"], [
            {"times": [.5, 5.0], "pitches": [74, 79], "expected_transposition": 2}])

    def test_moving_an_attack_preserves_the_original_release_and_pedal_control(self):
        from pretty_midi import PrettyMIDI

        notes = [note(.55, .75, 60), note(.8, .95, 60)]
        pedals = [{"stem": "piano", "start": .25, "end": 1.15}]
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "raw.mid"
            edited = Path(tmp) / "edited.mid"
            write_note_midi(source, notes, self.grid, {}, pedals=pedals)
            write_performance_edits(source, edited, [
                {"midi": 60, "note_start": .55, "field": "start", "to": .56}], 0)
            first, = PrettyMIDI(str(source)).instruments
            second, = PrettyMIDI(str(edited)).instruments
            self.assertEqual(read_piano_pedal(source, "piano", 0), read_piano_pedal(edited, "piano", 0))
        self.assertAlmostEqual(second.notes[0].start, .56, places=3)
        self.assertEqual([n.end for n in first.notes], [n.end for n in second.notes])
        self.assertEqual(first.notes[1].start, second.notes[1].start)

    def test_motif_release_requires_the_peer_and_reference_at_the_same_attack(self):
        pitches = [74, 79, 81, 77, 65]
        notes = [note(i * .5, (i + 1) * .5, pitch)
                 for i, pitch in enumerate(pitches)]
        notes += [note(4 + i * .5, 4 + (i + 1) * .5, pitch)
                  for i, pitch in enumerate(pitches)]
        reference = {"engine": "independent", "notes": [n.copy() for n in notes]}
        notes[0]["end"] = 1.5
        grid = Grid([0, 2, 4, 6, 8], 4, 8,
                    beats=[i / 2 for i in range(17)])
        peaks = [(n["start"], .96) for n in notes]
        pedal = [{"start": .1, "end": 1.5, "stem": "piano"}]
        edits = refine_motif_releases(notes, grid, peaks, pedal, [reference])
        self.assertEqual([(edit["midi"], edit["to"], edit["motif_peer"]) for edit in edits],
                         [(74, .5, 4)])
        reference["notes"][5]["end"] = 4.75
        self.assertEqual(refine_motif_releases(notes, grid, peaks, pedal, [reference]), [])


if __name__ == "__main__":
    unittest.main()
