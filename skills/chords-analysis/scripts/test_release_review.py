from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from mido import Message, MetaMessage, MidiFile, MidiTrack
import numpy as np

from performance_midi import write_performance_edits
from review_stem_releases import reviewed_clip


RATE = 22000


def note(start, end, pitch=57):
    return {"start": start, "end": end, "midi": pitch}


def sustained_audio(end, frequency=220, start=.38):
    times = np.arange(RATE * 2) / RATE
    return (.5 * np.sin(2 * np.pi * frequency * times)
            * np.clip((times - start) / .01, 0, 1) * np.clip((end - times) / .014, 0, 1))


class ReleaseReviewTests(unittest.TestCase):
    def test_two_audible_decays_can_extend_or_shorten_the_same_attack(self):
        waves = [sustained_audio(.83), sustained_audio(.85) * .6]
        for old in (.59, 1.10):
            with self.subTest(old=old):
                events = [note(.38, old)]
                edits, counts = reviewed_clip(events, [note(.40, .84)], waves, RATE, 0)
                self.assertEqual(counts, {"edited": 1})
                edit, = edits
                self.assertEqual(edit["note_start"], .38)
                self.assertAlmostEqual(edit["to"], .84, delta=.04)
                self.assertEqual(events[0]["end"], old)

    def test_disagreement_and_retrigger_are_left_for_listening(self):
        source = [note(.38, .53)]
        reference = [note(.40, .84)]
        waves = [sustained_audio(.83), sustained_audio(.85)]
        scenarios = [
            (source, [waves[0], sustained_audio(.64)], "no_agreement_in_stems"),
            ([*source, note(.73, .91)], waves, "outside_safe_range"),
            ([*source, note(.443, .63)], waves, "no_unique_attack_match"),
        ]
        for notes, stems, reason in scenarios:
            with self.subTest(reason=reason):
                edits, counts = reviewed_clip(notes, reference, stems, RATE, 0)
                self.assertFalse(edits)
                self.assertIn(reason, counts)

    def test_only_the_requested_track_changes_at_a_shared_pitch_and_tick(self):
        with TemporaryDirectory() as tmp:
            source, edited = (Path(tmp) / name for name in ("source.mid", "edit.mid"))
            tracks = [MidiTrack([MetaMessage("set_tempo", tempo=500000)])]
            for channel, stem in enumerate(("piano", "guitar")):
                tracks.append(MidiTrack([
                    MetaMessage("track_name", name=stem),
                    Message("control_change", channel=channel, control=7, value=80, time=10),
                    Message("note_on", channel=channel, note=60, velocity=73, time=86),
                    Message("note_off", channel=channel, note=60, time=192),
                ]))
            MidiFile(ticks_per_beat=480, tracks=tracks).save(source)
            write_performance_edits(source, edited, [{"midi": 60, "note_start": .1, "to": .35}], 0,
                                    allow_release_extension=True, track_name="guitar")
            before, after = MidiFile(source), MidiFile(edited)
            self.assertEqual(before.tracks[:2], after.tracks[:2])
            self.assertEqual(before.tracks[2][:-2], after.tracks[2][:-2])
            self.assertEqual(after.tracks[2][-2].time, 240)
