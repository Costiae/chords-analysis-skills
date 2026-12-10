"""Match the synthesized track balance to loudness measured on aligned stems."""

from importlib.resources import read_binary
from io import BytesIO
import math
import re
import shutil
import subprocess

from separation import read_separation


BALANCE_SUFFIX = ".mix-balance.json"


def aligned_audio(document, directory):
    """Resolve the exact model stems recorded in a transcription document."""
    import soundfile

    digest = document.get("source_sha256")
    if not digest:
        return {}
    models = {}
    for model, filename in document.get("separations", {}).items():
        result = read_separation(directory / filename)
        if result and result[0].get("source_sha256") == digest and result[0]["model"] == model:
            models[model] = result[1]
    reviewed = (document.get("accompaniment_review") or {}).get("reviewed_stems", {})
    references = {}
    for stem, details in document.get("stems", {}).items():
        path = models.get(details.get("model"), {}).get(stem)
        if path is None:
            continue
        replacement = directory / reviewed[stem] if stem in reviewed else path
        if replacement != path and replacement.is_file():
            try:
                a, b = soundfile.info(path), soundfile.info(replacement)
                if (a.frames, a.channels, a.samplerate) == (b.frames, b.channels, b.samplerate):
                    path = replacement
            except (OSError, RuntimeError):
                pass
        references[stem] = path
    return references


def track_volume_map(levels):
    """Apply relative attenuation, using the MIDI synth's squared CC7 amplitude curve."""
    deltas = {stem: reference - rendered for stem, (reference, rendered) in levels.items()}
    if not deltas:
        return {}
    anchor = max(deltas.values())
    return {stem: max(1, round(100 * 10 ** ((delta - anchor) / 40)))
            for stem, delta in deltas.items()}


def initial_channel_volume(track):
    for message in track:
        if message.time:
            break
        if message.type == "control_change" and message.control == 7:
            return message.value
    return None


def read_track_volumes(path):
    from mido import MidiFile

    result = {}
    for track in MidiFile(path, charset="utf-8").tracks:
        value = initial_channel_volume(track)
        if track.name and value is not None:
            result[track.name] = value
    return result


def gain_overrides(path, gains):
    """Convert relative decibel trims to CC7 values on distinct named MIDI tracks."""
    from mido import MidiFile

    tracks = MidiFile(path, charset="utf-8").tracks
    result = {}
    for name, db in gains.items():
        matches = [track for track in tracks if track.name == name
                   and any(message.type == "note_on" and message.velocity for message in track)]
        if len(matches) != 1:
            raise ValueError(f"Expected one sounding MIDI track named {name!r}")
        previous = initial_channel_volume(matches[0])
        previous = 100 if previous is None else previous
        value = round(10 ** min(math.log10(127), math.log10(previous) + db / 40)) if previous else 0
        result[name] = {"previous_cc7": previous, "trim_db": db, "cc7": value}
    return result


def with_channel_volume(track, value):
    from mido import Message, MidiTrack

    channel = next(message.channel for message in track if message.type == "note_on" and message.velocity)
    messages = MidiTrack()
    base = initial_channel_volume(track)
    scale = value / base if base else value / 100
    elapsed = 0
    for message in track:
        elapsed += message.time
        if message.type == "control_change" and message.control == 7 and message.channel == channel:
            if not elapsed:
                continue
            message = message.copy(value=min(127, round(message.value * scale)))
        messages.append(message)
    start = next((i for i, event in enumerate(messages)
                  if event.time or event.type not in ("track_name", "program_change")), len(messages))
    messages.insert(start, Message("control_change", channel=channel, control=7, value=value))
    return messages


def apply_track_volumes(source, destination, volumes):
    """Change channel levels while retaining every note, velocity and timestamp."""
    from mido import MidiFile

    midi = MidiFile(source, charset="utf-8")
    midi.tracks = [with_channel_volume(track, volumes[track.name]) if track.name in volumes else track
                   for track in midi.tracks]
    midi.save(destination)


def integrated_loudness(ffmpeg, path, wave=None):
    result = subprocess.run([ffmpeg, "-hide_banner", "-nostats", "-i", str(path),
                             "-af", "ebur128=framelog=verbose", "-f", "null", "-"],
                            input=wave, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            check=True, timeout=180)
    values = re.findall(rb"I:\s*(-?(?:[\d.]+|inf))\s+LUFS", result.stderr)
    if not values:
        raise ValueError("FFmpeg reported no integrated loudness")
    return float(values[-1])


def estimate_mix_balance(midi_path, references):
    """Render solo tracks using the preview soundfont and measure them against the stem audio."""
    from mido import MidiFile
    from midirenderer import render_wave_from

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or len(references) < 2:
        return {}
    midi = MidiFile(midi_path, charset="utf-8")
    conductor = [track for track in midi.tracks if all(message.is_meta for message in track)]
    soundfont = read_binary("pretty_midi", "TimGM6mb.sf2")
    levels = {}
    for track in midi.tracks:
        if track.name not in references or not any(message.type == "note_on" and message.velocity for message in track):
            continue
        solo = MidiFile(type=1, ticks_per_beat=midi.ticks_per_beat, charset="utf-8",
                        tracks=[*conductor, with_channel_volume(track, 100)])
        buffer = BytesIO()
        solo.save(file=buffer)
        synth = integrated_loudness(ffmpeg, "pipe:0", render_wave_from(soundfont, buffer.getvalue()))
        ref = integrated_loudness(ffmpeg, references[track.name])
        if math.isfinite(synth) and synth > -69:
            levels[track.name] = (max(-70, ref), synth)
    if len(levels) < 2:
        return {}
    controls = track_volume_map(levels)
    return {"method": "ebur128-stem-balance", "stems": {
        name: {"reference_lufs": source, "unbalanced_midi_lufs": rendered, "cc7": controls[name]}
        for name, (source, rendered) in levels.items()}}
