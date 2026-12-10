"""ADTOF drum events and their five-class General MIDI notation."""

import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory


DRUM_STEM = "drums"
DRUM_PART_NAME = "Drum kit candidate"
CYMBAL_CLASS = 49
# ADTOF combines the individual cymbals and toms into two of its five classes.
DRUM_CLASSES = {
    35: ("Kick", "F", "4", "normal"),
    38: ("Snare", "C", "5", "normal"),
    42: ("Hi-hat", "G", "5", "x"),
    47: ("Toms", "E", "5", "normal"),
    CYMBAL_CLASS: ("Cymbals", "A", "5", "x"),
}


def find_adtof(executable=None):
    configured = executable or os.environ.get("ADTOF_BIN")
    if configured:
        return shutil.which(configured) or str(Path(configured).expanduser().resolve())
    return shutil.which("adtof")


def cymbal_velocities(stem, attacks):
    """Map the recorded high-band transient strengths into a softer cymbal range."""
    import numpy as np
    from scipy.signal import butter, sosfilt
    import soundfile

    if not attacks:
        return []
    wave, rate = soundfile.read(stem, dtype="float32", always_2d=True)
    high_band = sosfilt(butter(3, (min(4500, rate * .19), min(12000, rate * .44)),
                              btype="bandpass", fs=rate, output="sos"), wave, axis=0)
    energy = np.r_[0, np.cumsum(np.mean(high_band ** 2, axis=1), dtype=np.float64)]

    def mean_energy(start, end):
        a, b = (min(len(wave), max(0, round(time * rate))) for time in (start, end))
        return (energy[b] - energy[a]) / max(1, b - a)

    levels = []
    for time in attacks:
        attack = mean_energy(time + .008, time + .075)
        background = mean_energy(time - .07, time - .014)
        levels.append(10 * np.log10(max(attack - .6 * background, .15 * attack, 1e-12)))
    quiet, loud = np.quantile(levels, (.18, .88))
    centre = (quiet + loud) / 2
    spread = max(10, loud - quiet)
    return [round(62 + 20 * np.clip(2 * (level - centre) / spread, -1, 1)) for level in levels]


def shape_cymbal_midi(source, destination, stem, audio_start):
    """Update only the generic cymbal strikes in an aligned performance MIDI."""
    from mido import MidiFile
    from pretty_midi import PrettyMIDI

    midi = MidiFile(source, charset="utf-8")
    clock = PrettyMIDI(str(source))
    attacks = []
    for track in midi.tracks:
        tick = 0
        for message in track:
            tick += message.time
            if (message.type == "note_on" and message.velocity and message.channel == 9
                    and message.note == CYMBAL_CLASS):
                attacks.append((message, clock.tick_to_time(tick) + audio_start))
    velocities = cymbal_velocities(stem, [time for _, time in attacks])
    for (message, _), velocity in zip(attacks, velocities):
        message.velocity = velocity
    midi.save(destination)


def transcribe_drums(stem, executable):
    import pretty_midi

    if not executable:
        raise ValueError("ADTOF is unavailable; set --adtof-bin or ADTOF_BIN")
    with TemporaryDirectory() as temporary:
        midi = Path(temporary) / "drums.mid"
        subprocess.run([executable, "--audio", str(stem), "--out", str(midi), "--device", "cpu"],
                       check=True, timeout=900)
        groups = pretty_midi.PrettyMIDI(str(midi)).instruments
    hits = [{"start": note.start, "end": note.end, "midi": note.pitch,
             "velocity": note.velocity / 127}
            for track in groups if track.is_drum for note in track.notes]
    unsupported = {hit["midi"] for hit in hits} - DRUM_CLASSES.keys()
    if unsupported:
        raise ValueError(f"Unexpected ADTOF MIDI percussion classes: {sorted(unsupported)}")
    cymbals = [hit for hit in hits if hit["midi"] == CYMBAL_CLASS]
    for hit, velocity in zip(cymbals, cymbal_velocities(stem, [hit["start"] for hit in cymbals])):
        hit["velocity"] = velocity / 127
    return sorted(hits, key=lambda hit: (hit["start"], hit["midi"]))


def annotate_drum_staff(document):
    """Write unpitched MusicXML using the exact drum numbers used in the MIDI."""
    from lxml import etree

    part_info = next((part for part in document.findall("part-list/score-part")
                      if part.findtext("part-name") == DRUM_PART_NAME), None)
    if part_info is None:
        return False
    part_id = part_info.get("id")
    part = document.find(f'part[@id="{part_id}"]')
    steps = {step: value for value, step in zip((0, 2, 4, 5, 7, 9, 11), "CDEFGAB")}
    notes = []
    for note in part.findall("measure/note"):
        pitch = note.find("pitch")
        if pitch is not None:
            number = (12 * (int(pitch.findtext("octave")) + 1)
                      + steps[pitch.findtext("step")] + int(float(pitch.findtext("alter", "0"))))
            notes.append((note, pitch, number))
    instrument_ids = {}
    for number in sorted({number for _, _, number in notes}):
        name = DRUM_CLASSES[number][0]
        instrument_id = f"{part_id}-D{number}"
        instrument_ids[number] = instrument_id
        item = etree.SubElement(part_info, "score-instrument", id=instrument_id)
        etree.SubElement(item, "instrument-name").text = name
    for number, instrument_id in instrument_ids.items():
        item = etree.SubElement(part_info, "midi-instrument", id=instrument_id)
        etree.SubElement(item, "midi-channel").text = "10"
        etree.SubElement(item, "midi-unpitched").text = str(number + 1)
    for note, pitch, number in notes:
        _, step, octave, head = DRUM_CLASSES[number]
        unpitched = etree.Element("unpitched")
        etree.SubElement(unpitched, "display-step").text = step
        etree.SubElement(unpitched, "display-octave").text = octave
        note.replace(pitch, unpitched)
        instrument = etree.Element("instrument", id=instrument_ids[number])
        at = max(note.index(item) for item in note if item.tag in ("duration", "tie"))
        note.insert(at + 1, instrument)
        accidental = note.find("accidental")
        if accidental is not None:
            note.remove(accidental)
        if head != "normal":
            notehead = etree.Element("notehead")
            notehead.text = head
            after = {"staff", "beam", "notations", "lyric", "play"}
            at = next((i for i, item in enumerate(note) if item.tag in after), len(note))
            note.insert(at, notehead)
    return True
