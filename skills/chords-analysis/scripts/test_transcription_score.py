from pathlib import Path
from importlib import import_module
from fractions import Fraction
import json
import math
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

from score_analysis import notation_score
from performance_midi import check_score_midi, read_performance_notes, write_note_midi
from score_context import write_score_midi, write_score_xml
from mix_balance import apply_track_volumes, gain_overrides, read_track_volumes, track_volume_map
from score_sheet import (PEDAL_RETAKE_ANCHOR, draw_pedal_marks, load_pedal_glyph,
                         main as render_sheet, midi_timeline, space_pedal_signs)
from transcription_score import build_score, main as export_transcription, time_grid


class LeadScoreTest(unittest.TestCase):
    def test_mix_supplies_pitched_melody_and_keeps_opening_pickup(self):
        exports = import_module("08_score")
        doc = {"song": {"source_sha256": "recording"}, "chords": [{"start": 0, "end": 4, "label": "G:min"}]}
        transcription = {"schema": "transcription-v1", "source_sha256": "recording", "notes": [
            {"start": 0.25, "end": 0.5, "midi": 55, "velocity": 0.7, "stem": "mix"},
            {"start": 0.25, "end": 0.5, "midi": 67, "velocity": 0.8, "stem": "mix"},
            {"start": 0.26, "end": 0.5, "midi": 79, "velocity": 0.4, "stem": "mix"},
            {"start": 1.0, "end": 1.4, "midi": 70, "velocity": 0.7, "stem": "mix"},
        ]}
        stats = {}
        score = exports.build_score(doc, {}, {}, struct={"downbeats": [1, 2.5], "meter": 3},
                                    stats=stats, transcription=transcription)
        melody = score.parts[0]
        self.assertEqual([note.pitch.midi for note in melody.recurse().getElementsByClass("Note")], [67, 70])
        self.assertEqual(stats["melody_source"], "transcription-mix")
        self.assertEqual(stats["grid_start_sec"], -0.5)

    def test_harmony_only_run_does_not_export_or_link_a_lead_score(self):
        exports = import_module("08_score")
        bundle = import_module("10_bundle")
        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            chords = out / "take.chords.json"
            chords.write_text(json.dumps({"chords": [{"start": 0, "end": 2, "label": "G:min"}]}))
            args = ["08_score.py", str(chords), "--outdir", tmp, "--no-pdf"]
            with patch.object(sys, "argv", args), patch("score_sheet.export_previews", return_value=[]):
                exports.main()
            self.assertTrue((out / "take.score.musicxml").is_file())
            self.assertFalse((out / "take.lead.musicxml").exists())
            (out / "take.lead.musicxml").touch()
            self.assertNotIn("lead.musicxml", {item["suffix"] for item in bundle.collect(out)[0]["files"]})


class TranscriptionScoreTest(unittest.TestCase):
    def test_stem_balance_matches_relative_levels_and_preserves_midi_notes(self):
        from mido import MidiFile, MidiTrack

        levels = track_volume_map({"piano": (-15, -35), "guitar": (-18, -33)})
        self.assertEqual(levels["piano"], 100)
        self.assertAlmostEqual(40 * math.log10(levels["guitar"] / 100), -5, delta=.1)
        with TemporaryDirectory() as tmp:
            source, dest = (Path(tmp) / name for name in ("dry.mid", "balanced.mid"))
            grid = time_grid({}, 2, 120, 4)
            notes = [{"start": .25, "end": .75, "midi": 65, "stem": "guitar", "velocity": .7},
                     {"start": .0, "end": .7, "midi": 60, "stem": "piano", "velocity": .8}]
            write_note_midi(source, notes, grid, {})
            original = MidiFile(source)
            apply_track_volumes(source, dest, levels)
            self.assertEqual(read_track_volumes(dest), levels)
            balanced = MidiFile(dest)
            for before, after in zip(original.tracks, balanced.tracks):
                self.assertEqual(before, MidiTrack(
                    event for event in after if not (event.type == "control_change" and event.control == 7)))
            trim = gain_overrides(dest, {"guitar": -7})["guitar"]
            self.assertEqual(trim["previous_cc7"], levels["guitar"])
            self.assertAlmostEqual(40 * math.log10(trim["cc7"] / levels["guitar"]), -7, delta=.25)
            with self.assertRaisesRegex(ValueError, "missing"):
                gain_overrides(dest, {"missing": -7})

    def test_overlapping_residual_notes_fit_one_staff_and_keep_their_midi_timing(self):
        from pretty_midi import PrettyMIDI

        spans = [(0, .75, 60), (0, .875, 62), (.125, .875, 64),
                 (.125, 1, 65), (.25, 1, 67), (.25, 1.125, 69)]
        document = {"schema": "transcription-v1", "notes": [
            {"start": start, "end": end, "midi": pitch, "stem": "other"}
            for start, end, pitch in spans]}
        timing = {}
        score = build_score(document, {}, "Residual", timing=timing)
        with TemporaryDirectory() as tmp:
            xml = write_score_xml(score, Path(tmp) / "residual.musicxml")
            midi = xml.with_suffix(".mid")
            write_note_midi(midi, timing["score_notes"], timing["grid"], {},
                            score_bars=timing["score_bars"])
            check_score_midi(xml, midi)
            xml_parts = ET.parse(xml).findall("part-list/score-part")
            self.assertEqual([part.findtext("part-name") for part in xml_parts],
                             ["Demucs other candidate"])
            track, = PrettyMIDI(str(midi)).instruments
            self.assertEqual(sorted((note.start, note.end, note.pitch) for note in track.notes), spans)

    def test_source_midi_export_shares_the_inferred_rhythm_with_the_lead(self):
        from pretty_midi import PrettyMIDI

        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            source = out / "take.transcription.json"
            audio = out / "take.wav"
            audio.touch()
            source.write_text(json.dumps({"schema": "transcription-v1", "notes": [
                {"start": t + .01, "end": t + .13, "midi": pitch, "stem": "mix"}
                for t, pitch in ((1/3, 65), (5/6, 67), (4/3, 69))]}))
            (out / "take.struct.json").write_text(json.dumps(
                {"meter": 3, "beats": [0, .5, 1, 1.5], "downbeats": [0, 1.5]}))
            chords = out / "take.chords.json"
            chords.write_text(json.dumps({"chords": [{"start": 0, "end": 1.5, "label": "F:maj"}]}))
            args = ["transcription_score.py", str(source), "--audio", str(audio), "--no-pdf"]
            with patch.object(sys, "argv", args), patch("score_sheet.export_previews"), patch(
                    "rhythm_snap.acoustic_attacks", return_value=[(.34, 1), (.84, 1), (1.34, 1)]):
                export_transcription()
            performance = out / "take.performance.mid"
            shared = out / "take.rhythm.struct.json"
            review = json.loads(shared.read_text())
            self.assertEqual(review["reviewed_triplet_beats"], [0, .5, 1])
            self.assertEqual(review["rhythm_snap"]["status"], "applied")
            self.assertEqual(len(review["rhythm_snap"]["changes"]), 3)
            track, = PrettyMIDI(str(performance)).instruments
            for event, expected in zip(sorted(track.notes, key=lambda n: n.start), (1/3, 5/6, 4/3)):
                self.assertAlmostEqual(event.start, expected, places=5)

            args = ["08_score.py", str(chords), "--performance-midi", str(performance),
                    "--struct", str(shared), "--outdir", tmp, "--no-pdf"]
            with patch.object(sys, "argv", args), patch("score_sheet.export_previews"):
                import_module("08_score").main()
            lead, = PrettyMIDI(str(out / "take.lead.mid")).instruments
            self.assertEqual([n.pitch for n in lead.notes], [65, 67, 69])
            for event, expected in zip(lead.notes, (1/3, 5/6, 4/3)):
                self.assertAlmostEqual(event.start, expected, places=5)

    def test_performance_and_score_midi_use_shared_keys_and_distinct_note_times(self):
        from mido import MidiFile
        from pretty_midi import PrettyMIDI

        document = {"schema": "transcription-v1", "notes": [
            {"start": 0.035, "end": 0.117, "midi": 58, "stem": "mix"},
            {"start": 0.119, "end": 0.23, "midi": 58, "stem": "mix"},
            {"start": 1.62, "end": 1.97, "midi": 67, "stem": "mix"},
        ]}
        structure = {"downbeats": [0.2, 1.7, 3.2], "meter": 3}
        analysis = {"song": {"key": "Bb major", "key_changes": [{"time": 1.7, "to": "G minor"}]},
                    "chords": [{"start": 0.2, "end": 1.7, "label": "Bb:maj"}]}
        grid = time_grid(structure, 3.2, 120, 4)
        pedals = [{"start": 0.087, "end": 0.29, "stem": "mix"}]
        with TemporaryDirectory() as tmp:
            performance = Path(tmp) / "take.performance.mid"
            notation = Path(tmp) / "take.transcribed.mid"
            write_note_midi(performance, document["notes"], grid, analysis, pedals=pedals)
            reviewed = read_performance_notes(performance, document, grid.start)
            timing = {}
            score = build_score(reviewed, structure, "Take", timing=timing, analysis=analysis)
            write_note_midi(notation, timing["score_notes"], timing["grid"], analysis,
                            score_bars=timing["score_bars"])
            for source in (performance, notation):
                self.assertEqual([m.key for t in MidiFile(source).tracks for m in t
                                  if m.type == "key_signature"], ["Bb", "Gm"])
            # Both close B-flat attacks share a grid slot in the notated version.
            notation_track = PrettyMIDI(str(notation)).instruments[0]
            self.assertEqual(len(notation_track.notes), 2)
            self.assertEqual(notation_track.control_changes, [])
            sustain = PrettyMIDI(str(performance)).instruments[0].control_changes
            self.assertEqual([(event.number, event.value) for event in sustain], [(64, 127), (64, 0)])
            for event, boundary in zip(sustain, ("start", "end")):
                self.assertLess(abs(event.time + grid.start - pedals[0][boundary]), 0.0004)
        self.assertEqual(len(reviewed["notes"]), len(document["notes"]))
        for source, recovered in zip(document["notes"], reviewed["notes"]):
            self.assertEqual(source["midi"], recovered["midi"])
            for field in ("start", "end"):
                self.assertLess(abs(source[field] - recovered[field]), 0.0004)
        self.assertEqual([key.mode for key in score.parts[0].recurse().getElementsByClass("Key")],
                         ["major", "minor"])

    def test_eighth_note_triplets_share_engraved_and_midi_timing(self):
        from pretty_midi import PrettyMIDI

        notes = [{"start": start, "end": end, "midi": pitch, "stem": "mix"}
                 for start, end, pitch in [(0.003, 0.15, 60), (0.17, 0.32, 62),
                                            (0.337, 0.49, 64), (0.50, 0.74, 65), (0.75, 0.98, 67)]]
        score = build_score({"schema": "transcription-v1", "notes": notes},
                            {"downbeats": [0, 2], "meter": 4}, "Triplets")
        with TemporaryDirectory() as tmp:
            xml_path = Path(tmp) / "take.musicxml"
            midi_path = xml_path.with_suffix(".mid")
            score.write("musicxml", fp=xml_path)
            score.write("midi", fp=midi_path)
            pitched = ET.parse(xml_path).findall(".//note[pitch]")
            midi = PrettyMIDI(str(midi_path)).instruments[0]
        self.assertEqual([note.findtext("time-modification/actual-notes") for note in pitched],
                         ["3", "3", "3", None, None])
        self.assertEqual([mark.get("type") for note in pitched for mark in note.findall("notations/tuplet")],
                         ["start", "stop"])
        for event, expected in zip(midi.notes, [0, 1 / 6, 1 / 3, 1 / 2, 3 / 4]):
            self.assertAlmostEqual(event.start, expected, places=3)

    def test_reviewed_late_offbeat_uses_the_last_triplet_slot(self):
        structure = {"downbeats": [0, 1.5], "beats": [0, 0.5, 1.0, 1.5],
                     "meter": 3, "reviewed_triplet_beats": [0.5]}
        notes = [{"start": 0.84, "end": 0.97, "midi": 67, "stem": "mix"}]
        timing = {}
        score = build_score({"schema": "transcription-v1", "notes": notes}, structure,
                            "Long-short rhythm", timing=timing)
        note, = timing["score_notes"]
        self.assertEqual((note["start"], note["end"]), (Fraction(5, 3), 2))
        rendered, = score.parts[0].recurse().notes
        self.assertEqual((rendered.offset, rendered.quarterLength), (Fraction(5, 3), Fraction(1, 3)))

    def test_triplet_chord_changes_keep_each_attack_in_musicxml(self):
        spans = [(0, 1.33, 70), (0.5, 1.5, 62), (0.5, 1.5, 65),
                 (0.835, 1.5, 72), (1, 1.5, 74), (1.335, 1.5, 70)]
        document = {"schema": "transcription-v1", "layout": "piano", "notes": [
            {"start": start, "end": end, "midi": pitch, "stem": "mix"} for start, end, pitch in spans]}
        structure = {"downbeats": [0, 1.5], "beats": [0, 0.5, 1.0, 1.5],
                     "meter": 3, "reviewed_triplet_beats": [0.5, 1.0]}
        timing = {}
        score = build_score(document, structure, "Triplet chord changes", timing=timing)
        with TemporaryDirectory() as tmp:
            xml = write_score_xml(score, Path(tmp) / "chords.musicxml")
            midi = xml.with_suffix(".mid")
            write_note_midi(midi, timing["score_notes"], timing["grid"], {},
                            score_bars=timing["score_bars"])
            check_score_midi(xml, midi)

    def test_changing_chords_share_one_triplet_bracket_per_beat_and_staff(self):
        pitches = [(0, .75, 62), (0, .5, 74), (1/3, .5, 75), (.5, 1.5, 74),
                   (0, .5, 50), (0, 1/6, 58), (.5, 1.5, 57),
                   (1.5, 1.5 + 4/3, 72), (2, 3, 60), (2, 3, 65),
                   (2+1/3, 2.5, 75), (2.5, 3, 74), (2.5+1/3, 3, 72)]
        document = {"schema": "transcription-v1", "layout": "piano", "notes": [
            {"start": start, "end": end, "midi": p, "stem": "mix"} for start, end, p in pitches]}
        structure = {"downbeats": [0, 1.5, 3], "meter": 3, "reviewed_triplet_beats": [0, 2, 2.5]}
        timing = {}
        score = build_score(document, structure, "Shared bracket", timing=timing)
        with TemporaryDirectory() as tmp:
            xml = write_score_xml(score, Path(tmp) / "take.musicxml")
            midi = xml.with_suffix(".mid")
            write_note_midi(midi, timing["score_notes"], timing["grid"], {},
                            score_bars=timing["score_bars"])
            check_score_midi(xml, midi)
            bar, next_bar = ET.parse(xml).findall("part/measure")
            for staff in ("1", "2"):
                self.assertEqual([mark.get("type") for event in bar.findall("note")
                                  if event.findtext("staff") == staff
                                  for mark in event.findall("notations/tuplet")], ["start", "stop"])
            self.assertEqual([mark.get("type") for mark in next_bar.findall("note/notations/tuplet")],
                             ["start", "stop", "start", "stop"])

    def test_layout_renderer_checks_an_existing_midi_without_rewriting_inputs(self):
        from mido import MidiFile

        notes = [{"start": 0.25, "end": 0.75, "midi": 60, "stem": "mix"}]
        timing = {}
        score = build_score({"schema": "transcription-v1", "notes": notes}, {}, "Layout", timing=timing)
        with TemporaryDirectory() as tmp:
            xml = Path(tmp) / "take.musicxml"
            midi = xml.with_suffix(".mid")
            score.write("musicxml", fp=xml)
            write_note_midi(midi, timing["score_notes"], timing["grid"], {},
                            score_bars=timing["score_bars"])
            source_xml = xml.read_bytes()
            source_midi = midi.read_bytes()
            args = ["score_sheet.py", str(xml), "--midi", str(midi)]
            with patch.object(sys, "argv", args), patch("score_sheet.export_sheet") as export:
                render_sheet()
                export.assert_called_once()
            self.assertEqual(xml.read_bytes(), source_xml)
            self.assertEqual(midi.read_bytes(), source_midi)

            altered = MidiFile(midi)
            next(message for message in altered.tracks[1] if message.type == "note_off").time += 1
            altered.save(midi)
            source_midi = midi.read_bytes()
            with patch.object(sys, "argv", args), patch("score_sheet.export_sheet") as export:
                with self.assertRaisesRegex(SystemExit, "^2$"):
                    render_sheet()
                export.assert_not_called()
            self.assertEqual(xml.read_bytes(), source_xml)
            self.assertEqual(midi.read_bytes(), source_midi)

    def test_piano_midi_engraves_two_staves_as_one_instrument(self):
        import pretty_midi

        performance = pretty_midi.PrettyMIDI()
        instrument = pretty_midi.Instrument(0)
        spans = [(0.25, 0.75, 45), (0.25, 0.75, 76), (0.375, 0.625, 79)]
        instrument.notes = [pretty_midi.Note(90, pitch, start, end) for start, end, pitch in spans]
        controls = [(0.125, 127), (0.5, 96), (0.875, 0), (1.0, 127), (1.05, 0),
                    (1.5, 127), (1.55, 0)]
        instrument.control_changes = [pretty_midi.ControlChange(64, value, time) for time, value in controls]
        performance.instruments.append(instrument)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "take.piano.mid"
            performance.write(str(path))
            args = ["transcription_score.py", str(path), "--piano-midi", "--no-pdf"]
            with patch.object(sys, "argv", args), patch("score_sheet.export_previews"):
                export_transcription()
            xml = ET.parse(path.with_suffix(".musicxml"))
            track, = pretty_midi.PrettyMIDI(str(path.with_suffix(".score.mid"))).instruments
        self.assertEqual(sorted((n.start, n.end, n.pitch) for n in track.notes), sorted(spans))
        self.assertEqual(len(xml.findall("part")), 1)
        self.assertEqual(xml.findtext("part/measure/attributes/staves"), "2")
        self.assertEqual({x.findtext("staff") for x in xml.findall(".//note[pitch]")}, {"1", "2"})
        self.assertEqual([(cc.time, cc.value) for cc in track.control_changes], controls)
        measure = xml.find("part/measure")
        divisions = int(measure.findtext("attributes/divisions"))
        groups = [d for d in measure.findall("direction") if d.find("direction-type/pedal") is not None]
        self.assertEqual([(d.find("direction-type/pedal").get("type"), d.findtext("staff"),
                           Fraction(int(d.findtext("offset")), divisions)) for d in groups],
                         [("start", "2", Fraction(1, 4)), ("change", "2", Fraction(2)),
                          ("stop", "2", Fraction(21, 10)), ("start", "2", Fraction(3)),
                          ("stop", "2", Fraction(16, 5))])
        self.assertTrue(all(d.find("direction-type/pedal").get("line") == "yes" for d in groups))
        self.assertEqual([d.find("direction-type/pedal").get("sign") for d in groups],
                         ["yes", "no", "no", "yes", "no"])
        playback = []
        for sound in measure.findall("sound[@damper-pedal]"):
            level = sound.get("damper-pedal")
            value = 127 if level == "yes" else 0 if level == "no" else round(float(level) * 127 / 100)
            playback.append((int(sound.findtext("offset")) / divisions / 2, value))
        self.assertEqual(playback, controls)

    def test_attack_connection_edits_source_releases_and_keeps_attack_groups(self):
        spans = [(0.02, .10, 72), (.03, .90, 76), (.20, .30, 47),
                 (.50, .63, 74), (.75, 1.03, 72)]
        document = {"schema": "transcription-v1", "notes": [
            {"start": start, "end": end, "midi": pitch, "stem": "mix"}
            for start, end, pitch in spans]}
        structure = {"downbeats": [0, 2, 4], "bpm": 120, "meter": 4}
        with TemporaryDirectory() as directory:
            take = Path(directory) / "take.transcription.json"
            take.write_text(json.dumps(document))
            take.with_name("take.struct.json").write_text(json.dumps(structure))
            args = ["transcription_score.py", str(take), "--piano-layout", "--connect-upper-attacks",
                    "--no-rhythm-snap", "--no-pdf"]
            with patch.object(sys, "argv", args), patch("score_sheet.export_previews"):
                export_transcription()
            updated = read_performance_notes(take.with_name("take.performance.mid"), document, 0)
            check_score_midi(take.with_name("take.transcribed.musicxml"), take.with_name("take.transcribed.mid"))
        for current, (start, _, pitch), end in zip(updated["notes"], spans, [.50, .50, .30, .75, 1.03]):
            self.assertEqual(current["midi"], pitch)
            self.assertAlmostEqual(current["start"], start, delta=.001)
            self.assertAlmostEqual(current["end"], end, delta=.001)
        grid = time_grid(structure, 2, 120, 4)
        lead = import_module("08_score").transcription_melody(updated, None, grid)
        self.assertEqual([event["midi"] for event in lead["notes"]], [76, 74, 72])

    def test_short_pedal_symbols_have_clearance_in_the_engraved_svg(self):
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
               '<g class="measure"><g class="pedal"><use xlink:href="#E651-a" '
               'transform="translate(1000, 200) scale(0.72, 0.72)"/></g><g class="pedal">'
               '<use xlink:href="#E655-a" transform="translate(980, 200) scale(0.72, 0.72)"/>'
               '</g></g></svg>')
        spaced = space_pedal_signs(svg)
        self.assertIn("translate(780, 200)", spaced)
        self.assertIn("translate(1200, 200)", spaced)

    def test_rendered_pedal_retake_is_a_notch_in_the_same_line(self):
        svg = ('<svg xmlns="http://www.w3.org/2000/svg"><g class="system">'
               '<g class="pedal"><rect x="100" y="200" width="1000" height="18"/>'
               '<rect x="100" y="40" width="18" height="178"/></g>'
               f'<g class="dir"><text x="700" y="400">{PEDAL_RETAKE_ANCHOR}</text></g>'
               '</g></svg>')
        result = draw_pedal_marks(svg)
        self.assertNotIn(PEDAL_RETAKE_ANCHOR, result)
        self.assertIn('L 610 209 L 700 109 L 790 209', result)
        self.assertIn('width="18" height="178"', result)

    def test_pedal_label_precedes_the_opening_hook_and_skips_continuations(self):
        import verovio

        svg = ('<svg xmlns="http://www.w3.org/2000/svg"><g class="system">'
               '<g class="staff"><path d="M0 60 L2000 60"/></g>'
               '<g class="pedal"><rect x="600" y="200" width="800" height="18"/>'
               '<rect x="600" y="40" width="18" height="178"/></g>'
               '<g class="pedal id-1 spanning"><rect x="100" y="200" width="120" height="18"/>'
               '<rect x="202" y="40" width="18" height="178"/></g></g></svg>')
        toolkit = verovio.toolkit()
        glyph = load_pedal_glyph(Path(toolkit.getResourcePath()), toolkit.getOptions()["font"])
        result = ET.fromstring(draw_pedal_marks(svg, pedal_glyph=glyph))
        label, = result.findall('.//{*}use[@class="pedal-start-label"]')
        self.assertEqual(label.get("{http://www.w3.org/1999/xlink}href"), "#E650-score-pedal-start")
        self.assertIsNotNone(result.find('.//{*}g[@id="E650-score-pedal-start"]/{*}path'))
        bracket = result.find('.//{*}g[@class="pedal"]')
        self.assertEqual(bracket.get("transform"), "translate(0, 365)")
        transform = label.get("transform")
        x = float(transform.split("(")[1].split(",")[0])
        scale = float(transform.rsplit("(", 1)[1][:-1])
        gx, _, width, _ = glyph[1]
        self.assertAlmostEqual(x + scale * (gx + width), 546, places=2)

    def test_accidentals_follow_key_and_note_order_across_voices(self):
        notes = [{"start": start, "end": end, "midi": pitch, "stem": "mix"}
                 for start, end, pitch in [(0, 0.25, 67), (0, 0.375, 66),
                                            (0.5, 0.75, 66), (0.75, 1, 65),
                                            (1, 1.25, 63), (1.25, 1.5, 70),
                                            (2, 2.25, 61), (2.25, 2.5, 65)]]
        score = build_score({"schema": "transcription-v1", "notes": notes},
                            {"downbeats": [0, 2, 4]}, "Accidentals",
                            analysis={"song": {"key": "Bb major",
                                               "key_changes": [{"time": 2, "to": "Db major"}]}})
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "accidentals.musicxml"
            xml = ET.parse(score.write("musicxml", fp=path))
        first, second = xml.findall("part/measure")
        self.assertEqual([(n.findtext("pitch/step"), n.findtext("voice"), n.findtext("accidental"))
                          for n in first.findall("note[accidental]")],
                         [("F", "1", "natural"), ("F", "2", "sharp")])
        self.assertEqual([(n.findtext("pitch/step"), n.findtext("pitch/alter"))
                          for n in second.findall("note[pitch]")], [("D", "-1"), ("F", None)])
        self.assertEqual(second.findall("note[accidental]"), [])

    def test_dense_piano_layout_keeps_one_voice_per_hand_and_individual_ties(self):
        spans = [(0, 1.5, 43), (0, 1.5, 60), (0, 1.625, 62),
                 (0, 1.75, 64), (0, 2.625, 65), (0.25, 2.25, 67)]
        notes = [{"start": start, "end": end, "midi": pitch, "stem": "mix"}
                 for start, end, pitch in spans]
        score = build_score({"schema": "transcription-v1", "layout": "piano", "notes": notes},
                            {"downbeats": [0, 1.5, 3], "meter": 3}, "Dense piano")
        with TemporaryDirectory() as tmp:
            path = score.write("musicxml", fp=Path(tmp) / "piano.musicxml")
            xml = ET.parse(path)
        self.assertEqual(xml.findtext("part/measure/attributes/staves"), "2")
        self.assertEqual(len(xml.findall("part")), 1)
        divisions = int(xml.findtext("part/measure/attributes/divisions"))
        pitched = xml.findall(".//note[pitch]")
        upper = [n for n in pitched if n.findtext("staff") == "1"]
        lower = [n for n in pitched if n.findtext("staff") == "2"]
        self.assertEqual(len({n.findtext("voice") for n in upper}), 1)
        self.assertEqual(len({n.findtext("voice") for n in lower}), 1)
        self.assertTrue(any(n.findtext("pitch/step") == "C" and n.findtext("pitch/octave") == "4"
                            for n in upper))
        self.assertEqual({n.findtext("pitch/octave") for n in lower}, {"2"})
        for step, duration in [("F", 5.25), ("G", 4)]:
            heads = [n for n in upper if n.findtext("pitch/step") == step]
            self.assertEqual(sum(int(n.findtext("duration")) for n in heads) / divisions, duration)
            ties = [{tie.get("type") for tie in n.findall("tie")} for n in heads]
            self.assertEqual(ties, [{"start"}, *([{"start", "stop"}] * (len(heads) - 2)), {"stop"}])

    def test_independent_sustain_removes_ties_without_replacing_the_score_midi(self):
        spans = [(0, 3, 54), (1, 2, 58), (2, 2.5, 57), (2.5, 3, 55), (1, 3, 69)]
        document = {"schema": "transcription-v1", "layout": "piano", "notes": [
            {"start": start, "end": end, "midi": pitch, "stem": "mix"}
            for start, end, pitch in spans]}
        grid = {"meter": 3, "downbeats": [0, 3, 6]}
        timing = {}
        baseline = build_score(document, grid, "Held bass", timing=timing)
        revised = build_score(document, grid, "Held bass", independent_sustains=True)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            xml = write_score_xml(baseline, root / "baseline.musicxml")
            engraved = write_score_xml(revised, root / "revised.musicxml")
            midi = root / "held.mid"
            write_note_midi(midi, timing["score_notes"], timing["grid"], {}, score_bars=timing["score_bars"])
            check_score_midi(xml, midi)
            check_score_midi(engraved, midi)
            before, after = ET.parse(xml), ET.parse(engraved)

        self.assertEqual(len(after.findall("part")), 1)
        self.assertEqual(after.findtext("part/measure/attributes/staves"), "2")
        def held_heads(tree):
            return [n for n in tree.findall(".//note[pitch]")
                    if n.findtext("pitch/step") == "F" and n.findtext("pitch/octave") == "3"]

        self.assertEqual(len(held_heads(before)), 4)
        sustain, = held_heads(after)
        self.assertEqual(sustain.findtext("staff"), "2")
        self.assertEqual(sustain.findtext("stem"), "down")
        self.assertEqual(sustain.findtext("type"), "half")
        self.assertIsNotNone(sustain.find("dot"))
        self.assertIsNone(sustain.find("tie"))

    def test_musicxml_retains_polyphonic_attacks_and_ties(self):
        notes = [
            {"start": 0.25, "end": 0.5, "midi": 48, "stem": "bass"},
            {"start": 1, "end": 1.25, "midi": 47, "stem": "piano"},
            {"start": 1.25, "end": 1.75, "midi": 60, "stem": "piano"},
            {"start": 1.25, "end": 1.75, "midi": 64, "stem": "piano"},
            {"start": 1.375, "end": 1.5, "midi": 67, "stem": "piano"},
        ]
        score = build_score(
            {"schema": "transcription-v1", "notes": notes},
            {"downbeats": [0, 1.5, 3], "bpm": 120, "meter": 3},
            "Polyphonic example",
        )
        with TemporaryDirectory() as tmp:
            path = write_score_xml(score, Path(tmp) / "draft.musicxml")
            self.assertEqual(len(ET.parse(path).findall("part/measure/attributes/staves")), 1)
            parsed = notation_score(path)
        piano, lower, bass = parsed["parts"]
        self.assertEqual((piano["name"], lower["name"], bass["name"]), ("Piano", "Piano", "Demucs bass candidate"))
        self.assertEqual([event["midi"] for event in lower["events"] if event["kind"] == "note"], [[47]])
        self.assertIn({"start_q": "0", "meter": [3, 4]}, piano["markers"])
        events = [event for event in piano["events"] if event["kind"] == "note"]
        self.assertEqual({(e["start_q"], e["duration_q"], tuple(e["midi"]),
                           e["heads"][0]["tie"]) for e in events}, {
            ("5/2", "1/2", (60, 64), "start"),
            ("11/4", "1/4", (67,), None),
            ("3", "1/2", (60, 64), "stop"),
        })
        held = next(e for e in events if e["start_q"] == "5/2")
        overlap = next(e for e in events if e["midi"] == [67])
        self.assertNotEqual(held["voice"], overlap["voice"])

    def test_keeps_notes_before_first_downbeat_and_after_rounding(self):
        score = build_score({"schema": "transcription-v1", "notes": [
            {"start": 0.25, "end": 0.50, "midi": 60, "stem": "mix"},
            {"start": 2.49, "end": 2.495, "midi": 62, "stem": "mix"},
        ]}, {"downbeats": [1, 2.5], "meter": 3}, "Recorded example")
        part = score.parts[0]
        self.assertEqual([(n.pitch.midi, n.getOffsetInHierarchy(part), n.quarterLength)
                          for n in part.recurse().notes], [(60, 1.5, 0.5), (62, 6.0, 0.25)])

    def test_reviewed_pickup_aligns_score_recording_and_midi_downbeat(self):
        from music21 import stream
        from mido import MidiFile

        structure = {"downbeats": [0.69, 2.15, 3.62], "beats": [0.69, 1.18, 1.66, 2.15],
                     "meter": 3, "pickup": {"start": 0, "quarter_length": "4/3", "beats": [0.18]}}
        notes = [{"start": start, "end": end, "midi": pitch, "stem": "mix"}
                 for start, end, pitch in [(0.02, 0.17, 73), (0.18, 0.25, 74), (0.53, 0.60, 70),
                                            (0.69, 1.18, 55), (2.15, 2.64, 53)]]
        document = {"schema": "transcription-v1", "notes": notes}
        timing = {}
        score = build_score(document, structure, "Pickup", timing=timing)
        measures = list(score.parts[0].getElementsByClass(stream.Measure))
        self.assertEqual([measure.number for measure in measures], [0, 1, 2])
        for measure, offset in zip(measures, [0, Fraction(4, 3), Fraction(13, 3)]):
            self.assertEqual(measure.offset, offset)
        self.assertEqual(measures[0].paddingLeft, Fraction(5, 3))
        self.assertEqual(timing["audio_map"][:6],
                         [[0, 0], [1 / 3, 0.18], [4 / 3, 0.69], [7 / 3, 1.18],
                          [10 / 3, 1.66], [13 / 3, 2.15]])
        grid = timing["grid"]
        full_grid = time_grid(structure, 3, 120, 4, engrave_pickup=False)
        self.assertAlmostEqual(full_grid.start, -0.77, places=9)
        with TemporaryDirectory() as tmp:
            xml = ET.parse(write_score_xml(score, Path(tmp) / "pickup.musicxml", grid.pickup_padding))
            self.assertEqual(xml.find("part/measure").get("implicit"), "yes")
            paths = [Path(tmp) / name for name in ("transcribed.mid", "lead.mid")]
            write_note_midi(paths[0], timing["score_notes"], grid, {},
                            score_bars=timing["score_bars"])
            write_score_midi(score, paths[1], grid.pickup_padding)
            for path in paths:
                midi = MidiFile(path)
                attacks = {}
                for track in midi.tracks:
                    ticks = 0
                    for message in track:
                        ticks += message.time
                        if message.type == "note_on" and message.velocity:
                            attacks[message.note] = ticks / midi.ticks_per_beat
                for pitch, position in [(73, 5 / 3), (74, 2), (70, 8 / 3), (55, 3), (53, 6)]:
                    self.assertAlmostEqual(attacks[pitch], position, delta=1 / midi.ticks_per_beat)
                playback, pitched = midi_timeline(path, 22 / 3, grid.pickup_padding)
                self.assertTrue(pitched)
                self.assertGreater(playback[0][1], 0)
                self.assertEqual(playback[0][0], 0)

    def test_complex_duration_closes_ties_on_every_chord_head(self):
        score = build_score({"schema": "transcription-v1", "notes": [
            {"start": 1.25, "end": 2.625, "midi": pitch, "stem": "piano"}
            for pitch in (60, 64, 67)
        ]}, {"downbeats": [0, 1.5, 3], "bpm": 120, "meter": 3}, "Tied chord")
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "draft.musicxml"
            score.write("musicxml", fp=path)
            xml = ET.parse(path)
        last_measure = xml.findall("part/measure")[-1]
        notes = last_measure.findall("note[pitch]")
        self.assertEqual(len(notes), 6)
        self.assertEqual([[tie.get("type") for tie in note.findall("tie")] for note in notes[-3:]],
                         [["stop"], ["stop"], ["stop"]])

    def test_midi_compacts_tempo_and_recording_map_preserves_beats(self):
        downbeats = [0]
        for duration in [1.5] * 6 + [2.19] + [1.5] * 6 + [1.8] * 6:
            downbeats.append(downbeats[-1] + duration)
        timing = {}
        score = build_score({"schema": "transcription-v1", "notes": [
            {"start": 0.35, "end": 1, "midi": 60, "stem": "mix"},
            {"start": downbeats[-1] - 0.5, "end": downbeats[-1], "midi": 64, "stem": "mix"},
        ]}, {"downbeats": downbeats, "beats": [0, 0.35, 1, 1.5], "meter": 3},
                            "Tempo example", timing=timing)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "draft.musicxml"
            score.write("musicxml", fp=path)
            xml = ET.parse(path)
            visible = [m.text for m in xml.findall(".//metronome/per-minute")]
            parsed = notation_score(path)
            midi = path.with_suffix(".mid")
            score.write("midi", fp=midi)
            playback, pitched = midi_timeline(midi, 57)
        self.assertEqual(visible, ["116", "100"])
        part = parsed["parts"][0]
        first_note = next(e for e in part["events"] if e["kind"] == "note")
        self.assertEqual(first_note["start_q"], "1")
        original = dict(timing["audio_map"])
        self.assertAlmostEqual(original[1], 0.35, places=6)
        self.assertAlmostEqual(original[2], 1.0, places=6)
        self.assertAlmostEqual(original[21], downbeats[7], places=6)
        self.assertTrue(pitched)
        self.assertEqual([position for position, _ in playback], [0, 39, 57])
        self.assertAlmostEqual(playback[1][1], original[39], places=4)
        self.assertAlmostEqual(playback[2][1], original[57], places=4)

    def test_transcription_playback_follows_a_local_slowdown_without_per_note_tempo(self):
        from bisect import bisect_right
        from mido import MidiFile
        from score_grid import playback_tempos

        beats = [0.0]
        for duration in [.5] * 32 + [.8] * 4 + [.5] * 16:
            beats.append(beats[-1] + duration)
        grid = time_grid({"downbeats": beats[::4], "beats": beats}, beats[-1], 120, 4)
        notes = [{"start": quarter, "end": quarter + .25, "midi": 60, "stem": "mix"}
                 for quarter, _ in grid.recording_timeline(grid.bars)[:-1]]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "tempo.mid"
            write_note_midi(path, notes, grid, {}, score_bars=grid.bars)
            playback, _ = midi_timeline(path, grid.positions[-1])
            tempos = [message for message in MidiFile(path).tracks[0] if message.type == "set_tempo"]
        self.assertEqual(len(tempos), len(playback_tempos(grid, grid.bars)))
        self.assertLess(len(tempos), 8)
        quarter_positions = [point[0] for point in playback]
        for quarter, seconds in grid.recording_timeline(grid.bars):
            slot = min(len(playback) - 2, bisect_right(quarter_positions, quarter) - 1)
            x0, y0 = playback[slot]
            x1, y1 = playback[slot + 1]
            self.assertAlmostEqual(y0 + (quarter - x0) * (y1 - y0) / (x1 - x0), seconds, delta=.041)


if __name__ == "__main__":
    unittest.main()
