"""Keep transcribed onset and release times in a MIDI with a compact tempo map."""

from bisect import bisect_right
from collections import Counter, defaultdict, deque
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

from drums import DRUM_STEM
from score_context import key_positions, notation_key
from score_grid import playback_tempos, tempo_plan

PERFORMANCE_SUFFIX = ".performance.mid"
PROGRAMS = {"vocals": 53, "bass": 33, "other": 4, "guitar": 27, "piano": 0, "mix": 0,
            "melody": 0, "harmony": 1}


def check_score_midi(musicxml, midi, pickup_padding=0):
    """Check the sounding pitch, onset and release of each engraved note at MIDI tick resolution."""
    from mido import MidiFile
    from score_analysis import notation_score

    file = MidiFile(midi)
    resolution = file.ticks_per_beat
    if file.type == 2 or resolution <= 0:
        raise ValueError("Score and MIDI comparison requires a shared quarter-note timeline")

    midi_notes = Counter()
    for track in file.tracks:
        tick = 0
        active = defaultdict(deque)
        for message in track:
            tick += message.time
            if message.type == "note_on" and message.velocity:
                active[message.channel, message.note].append(tick)
            elif message.type in ("note_off", "note_on"):
                starts = active[message.channel, message.note]
                if not starts:
                    raise ValueError("MIDI contains a note release without an attack")
                midi_notes[message.channel == 9, message.note, starts.popleft(), tick] += 1
        if any(active.values()):
            raise ValueError("MIDI contains an attack without a note release")

    score_notes = Counter()
    for part in notation_score(musicxml)["parts"]:
        held = defaultdict(deque)
        events = (event for event in part["events"]
                  if event["kind"] in ("note", "unpitched") and not event["grace"])
        for event in sorted(events, key=lambda event: Fraction(event["start_q"])):
            start_q = Fraction(event["start_q"]) + pickup_padding
            end_q = start_q + Fraction(event["duration_q"])
            for head in event["heads"]:
                pitch, tie = head["midi"], head["tie"]
                drum = pitch is None
                if drum:
                    pitch = head["drum_midi"]
                if pitch is None:
                    raise ValueError("A score note has no MIDI pitch")
                start = start_q
                if tie in ("stop", "continue"):
                    starts = held[pitch, start_q]
                    if not starts:
                        raise ValueError("The score contains a tie continuation without an attack")
                    start = starts.popleft()
                if tie in ("start", "continue"):
                    held[pitch, end_q].append(start)
                else:
                    score_notes[drum, pitch, round(start * resolution), round(end_q * resolution)] += 1
        if any(held.values()):
            raise ValueError("The score contains a tie without a release")
    if score_notes != midi_notes:
        added = sum((score_notes - midi_notes).values())
        missing = sum((midi_notes - score_notes).values())
        raise ValueError(f"Score and MIDI note positions differ ({added} score-only, {missing} MIDI-only)")


def reuse_notation_tempos(reference, generated, pickup_padding, end_q):
    """Recover an earlier tempo map after verifying the other events are equivalent."""
    from mido import MidiFile, merge_tracks

    old, new = MidiFile(reference), MidiFile(generated)
    if (old.type, old.ticks_per_beat, len(old.tracks)) != (new.type, new.ticks_per_beat, len(new.tracks)):
        raise ValueError("The previous notation MIDI has a different tick resolution or track layout")

    def events(track):
        tick = 0
        messages = Counter()
        for message in track:
            tick += message.time
            if message.type not in ("set_tempo", "end_of_track"):
                messages[tick, str(message.copy(time=0))] += 1
        return messages

    if any(events(a) != events(b) for a, b in zip(old.tracks, new.tracks)):
        raise ValueError("The previous notation MIDI has different non-tempo events")
    tempos = {Fraction(0): 500000}
    tick = 0
    for message in merge_tracks(old.tracks):
        tick += message.time
        position = max(0, Fraction(tick, old.ticks_per_beat) - pickup_padding)
        if message.type == "set_tempo" and position < end_q:
            tempos[position] = message.tempo
    return sorted(tempos.items())


def write_note_midi(destination, notes, grid, analysis, score_bars=None, pedals=(), damper=(), track_volumes=None):
    """Write note events expressed in recording seconds or engraved quarter notes."""
    from mido import Message, MetaMessage, MidiFile, MidiTrack, bpm2tempo, second2tick, tick2second

    resolution = 960
    file = MidiFile(type=1, ticks_per_beat=resolution, charset="utf-8")
    conductor = []
    anchors = []
    seconds = 0.0
    bar_count = score_bars if score_bars is not None else grid.bars
    if score_bars is None:
        tempos = [(grid.positions[bar], bpm2tempo(bpm)) for bar, bpm in tempo_plan(grid, bar_count)]
    else:
        tempos = [(quarter + grid.pickup_padding, tempo) for quarter, tempo in playback_tempos(grid, bar_count)]
    for quarter, tempo in tempos:
        tick = round(quarter * resolution) if anchors else 0
        if anchors:
            last_seconds, last_tick, last_tempo = anchors[-1]
            seconds = last_seconds + tick2second(tick - last_tick, resolution, last_tempo)
        anchors.append((seconds, tick, tempo))
        conductor.append((tick, MetaMessage("set_tempo", tempo=tempo)))
    anchor_seconds = [second for second, _, _ in anchors]

    def at_time(audio_time):
        elapsed = max(0, audio_time - grid.start)
        second, tick, tempo = anchors[bisect_right(anchor_seconds, elapsed) - 1]
        return tick + round(second2tick(elapsed - second, resolution, tempo))

    previous = None
    for bar, signature in enumerate(grid.signatures[:bar_count]):
        if signature != previous:
            n, d = signature
            conductor.append((round(grid.positions[bar] * resolution) if bar else 0,
                              MetaMessage("time_signature", numerator=n, denominator=d)))
            previous = signature
    for position, label in key_positions(analysis, grid, bar_count):
        key = notation_key(label)
        if key.mode in ("major", "minor") and abs(key.sharps) <= 7:
            name = key.tonic.name.replace("-", "b") + ("m" if key.mode == "minor" else "")
            tick = 0 if position == grid.positions[0] else round(position * resolution)
            conductor.append((tick, MetaMessage("key_signature", key=name)))
    for section in (analysis.get("structure") or {}).get("segments", []):
        if section.get("label") not in (None, "start", "end"):
            position = grid.quant(section["start"])
            if position is not None and position < grid.positions[bar_count]:
                tick = round(position * resolution) if score_bars is not None else at_time(section["start"])
                conductor.append((tick, MetaMessage("marker", text=section["label"])))

    def append_track(events):
        track = MidiTrack()
        previous = 0
        for tick, event in sorted(events, key=lambda item: (item[0], item[1].type == "note_on")):
            track.append(event.copy(time=tick - previous))
            previous = tick
        file.tracks.append(track)

    append_track(conductor)
    by_stem = defaultdict(list)
    for note in notes:
        by_stem[note["stem"]].append(note)
    pedals_by_stem = defaultdict(list)
    for pedal in pedals:
        pedals_by_stem[pedal["stem"]].append(pedal)
    damper_by_stem = defaultdict(list)
    for event in damper:
        damper_by_stem[event["stem"]].append(event)
    channels = iter(channel for channel in range(16) if channel != 9)
    if len(by_stem.keys() - {DRUM_STEM}) > 15:
        raise ValueError("Too many instrument tracks for one MIDI file")
    for stem, notes in by_stem.items():
        channel = 9 if stem == DRUM_STEM else next(channels)
        events = [(0, MetaMessage("track_name", name=stem)),
                  (0, Message("program_change", channel=channel, program=PROGRAMS.get(stem, 0)))]
        if track_volumes and stem in track_volumes:
            events.append((0, Message("control_change", channel=channel, control=7, value=track_volumes[stem])))
        for pedal in pedals_by_stem[stem]:
            events.extend((at_time(pedal[boundary]), Message("control_change", channel=channel, control=64, value=value))
                          for boundary, value in (("start", 127), ("end", 0)))
        for event in damper_by_stem[stem]:
            tick = at_time(event["time"]) if score_bars is None else round(event["time"] * resolution)
            events.append((tick, Message("control_change", channel=channel, control=64, value=event["value"])))
        for note in notes:
            pitch = note["midi"]
            if score_bars is None:
                start, end = at_time(note["start"]), at_time(note["end"])
            else:
                start, end = round(note["start"] * resolution), round(note["end"] * resolution)
            velocity = max(1, min(127, round(127 * note.get("velocity", 0.7))))
            events.append((start, Message("note_on", channel=channel, note=pitch, velocity=velocity)))
            events.append((max(start + 1, end), Message("note_off", channel=channel, note=pitch)))
        append_track(events)
    with TemporaryDirectory(dir=destination.parent) as work:
        path = Path(work) / destination.name
        file.save(path)
        path.replace(destination)


def read_performance_notes(path, document, audio_start):
    """Read back MIDI edits as events on the recording's time axis."""
    from pretty_midi import PrettyMIDI

    original_stems = {note["stem"] for note in document["notes"]}
    default_stem = next(iter(original_stems)) if len(original_stems) == 1 else "mix"
    tracks = [track for track in PrettyMIDI(str(path)).instruments
              if track.notes and (not track.is_drum or DRUM_STEM in original_stems)]
    notes = []
    for track in tracks:
        stem = DRUM_STEM if track.is_drum else track.name or default_stem
        if len(tracks) == 1 and stem not in original_stems:
            stem = default_stem
        for note in track.notes:
            start, end = max(0, note.start + audio_start), note.end + audio_start
            if start < end:
                notes.append({"start": start, "end": end, "midi": note.pitch,
                              "stem": stem, "velocity": note.velocity / 127})
    if not notes:
        raise ValueError(f"No recognized note tracks in {path}")
    damper = (piano_damper_events(tracks[0], notes[0]["stem"], audio_start)
              if len(tracks) == 1 and not tracks[0].is_drum else [])
    return {**document, "notes": sorted(notes, key=lambda note: (note["start"], note["midi"])),
            "damper": damper}


def piano_damper_events(track, stem, audio_start):
    """Read CC64 values on the recording clock for one piano instrument."""
    if track.is_drum or not 0 <= track.program <= 7:
        return []
    return [{"time": max(0, audio_start + event.time), "value": event.value, "stem": stem}
            for event in track.control_changes if event.number == 64]


def read_piano_pedal(path, stem, audio_start):
    from pretty_midi import PrettyMIDI

    tracks = [track for track in PrettyMIDI(str(path)).instruments if track.notes]
    if len(tracks) != 1 or tracks[0].is_drum or not 0 <= tracks[0].program <= 7:
        raise ValueError("Pedal release refinement expects one piano track")
    intervals = []
    down = None
    for event in tracks[0].control_changes:
        if event.number != 64:
            continue
        time = audio_start + event.time
        if event.value >= 64:
            if down is None:
                down = time
        elif down is not None:
            intervals.append({"stem": stem, "start": down, "end": time})
            down = None
    return intervals


def write_performance_edits(source, destination, changes, audio_start, *, allow_release_extension=False,
                            track_name=None):
    """Move selected note events while preserving the original MIDI clock and controllers."""
    from mido import MidiFile
    from pretty_midi import PrettyMIDI
    from shutil import copyfile

    if not changes:
        copyfile(source, destination)
        return
    clock = PrettyMIDI(str(source))
    file = MidiFile(source, charset="utf-8")
    by_attack = defaultdict(dict)
    for item in changes:
        key = item["midi"], clock.time_to_tick(item["note_start"] - audio_start)
        by_attack[key][item.get("field", "end")] = clock.time_to_tick(item["to"] - audio_start)
    tracks = file.tracks if track_name is None else [track for track in file.tracks if track.name == track_name]
    if track_name is not None and len(tracks) != 1:
        raise ValueError(f"Expected one MIDI track named {track_name!r}")
    for track in tracks:
        active = defaultdict(deque)
        tick = 0
        timed = []
        shifted = False
        for event in track:
            tick += event.time
            target = tick
            if event.type == "note_on" and event.velocity:
                edit = by_attack.pop((event.note, tick), {})
                target = edit.get("start", tick)
                active[event.channel, event.note].append((target, edit))
            elif event.type in ("note_off", "note_on"):
                starts = active[event.channel, event.note]
                if starts:
                    attack, edit = starts.popleft()
                    target = edit.get("end", tick)
                    if edit and not 0 <= attack < target:
                        raise ValueError("A refined MIDI note needs a positive duration")
                    if edit and target > tick and not allow_release_extension:
                        raise ValueError("A refined MIDI release cannot be extended")
            shifted |= target != tick
            timed.append((target, event))
        if shifted:
            tick = 0
            for index, (target, event) in enumerate(sorted(timed, key=lambda item: (
                    item[0], item[1].type == "note_on" and item[1].velocity > 0))):
                track[index] = event.copy(time=target - tick)
                tick = target
    if by_attack:
        raise ValueError("A timing edit could not be linked to its source MIDI attack")
    file.save(destination)
