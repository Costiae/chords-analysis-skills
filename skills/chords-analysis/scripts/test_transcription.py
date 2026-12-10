import importlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from accompaniment import transfer_shared_signal
from note_articulation import join_vocal_sustains, review_guitar_releases
from separation import FOUR_STEMS, cached_separation, filter_quiet_vocal_notes, separate_stems

transcription = importlib.import_module("01e_transcribe")


class TranscriptionTests(unittest.TestCase):
    def test_cymbal_calibration_keeps_other_hits_and_reuses_recorded_dynamics(self):
        import numpy as np
        import soundfile
        from mido import Message, MidiFile, MidiTrack
        from drums import shape_cymbal_midi

        with tempfile.TemporaryDirectory() as tmp:
            source, waves, edited = (Path(tmp) / name for name in ("before.mid", "drums.wav", "after.mid"))
            rate = 24000
            samples = np.zeros(rate)
            hit = np.sin(2 * np.pi * 7000 * np.arange(1440) / rate)
            samples[4800:6240] = .03 * hit
            samples[14400:15840] = .30 * hit
            soundfile.write(waves, samples, rate)
            MidiFile(ticks_per_beat=480, tracks=[MidiTrack([
                Message("note_on", channel=9, note=49, velocity=100, time=192),
                Message("note_off", channel=9, note=49, time=48),
                Message("note_on", channel=9, note=38, velocity=100, time=48),
                Message("note_off", channel=9, note=38, time=48),
                Message("note_on", channel=9, note=49, velocity=100, time=240),
                Message("note_off", channel=9, note=49, time=48),
            ])]).save(source)
            shape_cymbal_midi(source, edited, waves, 0)
            before, after = MidiFile(source).tracks[0], MidiFile(edited).tracks[0]
            self.assertEqual(before[1:4], after[1:4])
            self.assertEqual([event.time for event in before], [event.time for event in after])
            self.assertLess(after[0].velocity, after[4].velocity)
            self.assertLess(after[4].velocity, 100)

    def test_drum_kit_uses_percussion_notes_in_midi_and_musicxml(self):
        import pretty_midi
        from performance_midi import check_score_midi, read_performance_notes, write_note_midi
        from score_analysis import notation_score
        from score_context import write_score_xml
        from transcription_score import build_score

        events = [{"start": start, "end": end, "midi": value, "stem": stem, "velocity": .75}
                  for start, end, value, stem in ((.13, .18, 35, "drums"), (.18, .25, 35, "drums"),
                                                  (.13, .25, 42, "drums"), (.13, .25, 35, "bass"))]
        doc = {"schema": "transcription-v1", "notes": events}
        timing = {}
        score = build_score(doc, {}, "Band", timing=timing)
        with tempfile.TemporaryDirectory() as tmp:
            xml, midi = (Path(tmp) / name for name in ("kit.musicxml", "kit.mid"))
            write_score_xml(score, xml, drum_kit=True)
            write_note_midi(midi, timing["score_notes"], timing["grid"], {}, score_bars=timing["score_bars"])
            check_score_midi(xml, midi)
            tracks = pretty_midi.PrettyMIDI(str(midi)).instruments
            percussion = next(track for track in tracks if track.is_drum)
            self.assertEqual(sorted(n.pitch for n in percussion.notes), [35, 35, 42])
            replay = read_performance_notes(midi, doc, 0)["notes"]
            self.assertEqual(sorted(n["midi"] for n in replay if n["stem"] == "drums"), [35, 35, 42])
            parsed = notation_score(xml)["parts"][-1]["events"]
            self.assertEqual(sorted(h["drum_midi"] for e in parsed if e["kind"] == "unpitched"
                                    for h in e["heads"] if h["tie"] not in ("continue", "stop")), [35, 35, 42])

    def test_accompaniment_spill_reduction_conserves_the_pair(self):
        import numpy as np

        rate = 22050
        t = np.arange(rate * 2, dtype=np.float32) / rate
        keys = np.sin(2 * np.pi * 294 * t) * ((t > .12) & (t < 1.6))
        strings = np.sin(2 * np.pi * 440 * t) * ((t > .35) & (t < 1.8))
        keys = np.column_stack((keys, .8 * keys))
        strings = np.column_stack((.7 * strings, strings))
        first = .84 * keys + .16 * strings
        second = .84 * strings + .16 * keys
        move = transfer_shared_signal(first, second)
        np.testing.assert_allclose((first + move) + (second - move), first + second, atol=1e-6)
        for estimated, corrected, target in ((first, first + move, keys), (second, second - move, strings)):
            self.assertLess(np.linalg.norm(corrected - target), .75 * np.linalg.norm(estimated - target))

    def test_vocal_sustain_joins_estimated_splits_and_keeps_real_rearticulation(self):
        import numpy as np

        sr = 22050
        times = np.arange(sr * 2) / sr
        wave = .4 * np.sin(2 * np.pi * 220 * times + .7 * np.sin(2 * np.pi * 5 * times))
        wave[(times >= .96) & (times < 1.04)] = 0
        notes = [{"start": .1, "end": .5, "midi": 57}, {"start": .5, "end": .98, "midi": 57},
                 {"start": 1.02, "end": 1.7, "midi": 57}]
        joined, changes = join_vocal_sustains(notes, wave, sr)
        self.assertEqual(joined, [{**notes[0], "end": .98}, notes[2]])
        self.assertEqual([item["removed_attack"] for item in changes], [.5])
        self.assertEqual(notes[0]["end"], .5)

    def test_guitar_releases_follow_the_matching_pitch_without_moving_transients(self):
        import numpy as np

        sr = 22050
        times = np.arange(sr * 2) / sr
        # A second note rings on while a lower note is muted early.
        wave = (.4 * np.sin(2 * np.pi * 220 * times) * ((.15 <= times) & (times < .53))
                + .4 * np.sin(2 * np.pi * 329.63 * times) * ((.23 <= times) & (times < .73)))
        notes = [{"start": .15, "end": .9, "midi": 57}, {"start": .23, "end": .68, "midi": 64}]
        edited, changes = review_guitar_releases(notes, wave, sr)
        self.assertEqual([n["start"] for n in edited], [.15, .23])
        self.assertAlmostEqual(edited[0]["end"], .53, delta=.04)
        self.assertAlmostEqual(edited[1]["end"], .73, delta=.04)
        self.assertEqual({item["midi"] for item in changes}, {57, 64})

    def test_vocal_activity_keeps_exposed_soft_notes_and_rejects_separation_floor(self):
        import librosa
        import numpy as np

        sr = 22050
        samples = np.sin(2 * np.pi * 220 * np.arange(sr) / sr)
        stem = np.concatenate((samples * 0.5, samples * 0.0005, samples * 0.0005))
        mix = np.concatenate((samples * 0.6, samples * 0.6, samples * 0.0005))
        notes = [{"start": 0.2, "end": 0.8}, {"start": 1.2, "end": 1.8},
                 {"start": 2.2, "end": 2.8}]
        with patch.object(librosa, "load", return_value=(mix, sr)):
            self.assertEqual(filter_quiet_vocal_notes(notes, stem, Path("mix.wav"), sr),
                             [notes[0], notes[2]])

    def test_default_uses_original_even_when_candidate_cache_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / "take.wav"
            audio.write_bytes(b"real source fingerprint")
            event = {"start": 0.1, "end": 0.5, "midi": 60, "velocity": 0.5}
            with patch.object(transcription, "cached_separation") as cache, \
                    patch.object(transcription, "transcribe", return_value=[event]) as predict:
                self.assertTrue(transcription.process(audio, root, [], 0.5, 0.3, 60))
            cache.assert_not_called()
            self.assertEqual(predict.call_args.args[0], audio)
            result = json.loads((root / "take.transcription.json").read_text())
            self.assertEqual(result["status"], "mix-only-draft")
            self.assertEqual(result["stems"]["mix"]["midi"], "take.midi")
            self.assertEqual([p.name for p in root.glob("*.midi")], ["take.midi"])

    def test_format_resets_beat_per_bar_and_ignores_mismatched_transcription(self):
        format_chords = importlib.import_module("02_format")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "take.raw.json"
            raw.write_text(json.dumps({
                "song": {"title": "take", "duration_sec": 4, "source_sha256": "this-take"},
                "chords": [{"start": 2.0, "end": 4.0, "label": "C:maj"}],
            }))
            structure = root / "take.struct.json"
            structure.write_text(json.dumps({
                "beats": [i * 0.5 for i in range(8)], "downbeats": [0, 2], "meter": 4,
            }))
            notes = root / "take.transcription.json"
            notes.write_text(json.dumps({"source_sha256": "other-take", "notes": [{}]}))
            format_chords.process(raw, root, None, structure, transcription_file=notes)
            result = json.loads((root / "take.chords.json").read_text())
        self.assertEqual((result["chords"][0]["bar"], result["chords"][0]["beat"]), (2, 1))
        self.assertNotIn("transcription", result)

    def test_midi_uses_filtered_events_with_original_onsets(self):
        import pretty_midi

        raw = [
            {"start": 0.05, "end": 0.45, "midi": 60, "velocity": 0.5},
            {"start": 0.06, "end": 0.12, "midi": 64, "velocity": 0.4},
            {"start": 0.20, "end": 0.65, "midi": 62, "velocity": 0.7},
        ]
        notes = transcription.filter_events(raw, duration=0.6, monophonic=True)
        self.assertEqual([(n["start"], n["end"], n["midi"]) for n in notes],
                         [(0.05, 0.20, 60), (0.20, 0.60, 62)])
        self.assertEqual(raw[0]["end"], 0.45)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "voice.mid"
            transcription.midi_from_notes(notes, "vocals").write(str(path))
            exported = pretty_midi.PrettyMIDI(str(path)).instruments[0].notes
        self.assertEqual(len(exported), len(notes))
        for played, event in zip(exported, notes):
            self.assertEqual(played.pitch, event["midi"])
            self.assertAlmostEqual(played.start, event["start"], delta=0.002)
            self.assertAlmostEqual(played.end, event["end"], delta=0.002)

    def test_stereo_cache_validates_source_and_stem_length(self):
        import numpy as np
        import soundfile as sf

        def separate(mix, *, sample_rate, model):
            self.assertEqual(sample_rate, 44100)
            self.assertEqual(mix.shape[0], 2)
            self.assertFalse(mix[0].equal(mix[1]))
            return mix, {name: mix for name in FOUR_STEMS}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            audio = root / "stereo.wav"
            wave = np.column_stack((np.full(480, 0.3), np.full(480, 0.1)))
            sf.write(audio, wave, 48000)
            with patch("demucs_infer.separate_tensor", side_effect=separate) as model:
                first = separate_stems(audio, root)
                self.assertEqual(first[0]["frames"], 441)
                self.assertEqual(separate_stems(audio, root)[2], first[2])
                self.assertEqual(model.call_count, 1)
                sf.write(first[1]["bass"], wave[:2], 44100)
                self.assertIsNone(cached_separation(audio, root))
                self.assertNotEqual(separate_stems(audio, root)[1], first[1])
                sf.write(audio, wave * 0.5, 48000)
                self.assertIsNone(cached_separation(audio, root))
                self.assertNotEqual(separate_stems(audio, root)[2], first[2])


if __name__ == "__main__":
    unittest.main()
