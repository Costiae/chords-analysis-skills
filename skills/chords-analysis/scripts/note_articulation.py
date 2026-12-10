"""Use the isolated recording to review MIDI attacks and releases before engraving."""

from collections import defaultdict

import numpy as np


def join_vocal_sustains(notes, waveform, sample_rate):
    """Remove a same-pitch boundary only if pitch and level continue across it."""
    pairs = list(zip(notes, notes[1:]))

    def close_same_pitch(left, right):
        return left["midi"] == right["midi"] and 0 <= right["start"] - left["end"] <= .075

    if not any(close_same_pitch(left, right) for left, right in pairs):
        return notes, []

    import librosa

    hop = round(sample_rate * .01)
    frame_length = round(sample_rate * .046)
    levels = librosa.feature.rms(y=waveform, frame_length=frame_length, hop_length=hop)[0]
    f0 = librosa.yin(waveform, fmin=75, fmax=950, sr=sample_rate,
                     frame_length=frame_length, hop_length=hop)
    pitch = librosa.hz_to_midi(f0)

    def span(values, start, end):
        first = max(0, round(start * sample_rate / hop))
        last = max(0, round(end * sample_rate / hop))
        return values[first:last]

    def continuous(left, right):
        release, attack = left["end"], right["start"]
        bridge = span(pitch, release - .03, attack + .03)
        middle = span(levels, release - .025, attack + .025)
        before = span(levels, release - .10, release - .035)
        after = span(levels, attack + .035, attack + .10)
        if not all(len(part) for part in (bridge, middle, before, after)):
            return False
        shoulder = max(np.median(before), np.median(after))
        return (shoulder > 1e-6 and np.quantile(middle, .2) >= .56 * shoulder
                and np.mean(np.abs(bridge - right["midi"]) <= .8) >= .70)

    output, changes = [dict(notes[0])], []
    for event in notes[1:]:
        previous = output[-1]
        if close_same_pitch(previous, event) and continuous(previous, event):
            changes.append({"midi": event["midi"], "previous_end": previous["end"],
                            "removed_attack": event["start"], "new_end": event["end"]})
            previous["end"] = event["end"]
            previous.pop("pitch_bends", None)
        else:
            output.append(dict(event))
    return output, changes


def pitch_envelopes(waveform, sample_rate, hop, pitches):
    """Measure energy around each candidate's first three harmonics in short blocks."""
    import librosa
    from scipy.ndimage import median_filter

    n_fft = 4096
    win_length = min(n_fft, round(sample_rate * .093))
    padded = np.pad(waveform, n_fft // 2)
    frames = 1 + len(waveform) // hop
    bins = np.fft.rfftfreq(n_fft, 1 / sample_rate)
    weights = (1., .45, .25)
    bands = {}
    for pitch in pitches:
        frequency = float(librosa.midi_to_hz(pitch))
        ranges = []
        for harmonic, weight in enumerate(weights, 1):
            center = harmonic * frequency
            radius = max(1.5 * bins[1], center * .018)
            lo, hi = np.searchsorted(bins, (center - radius, center + radius))
            if lo < hi:
                ranges.append((lo, hi, weight))
        bands[pitch] = ranges
    traces = {pitch: np.empty(frames, dtype=np.float32) for pitch in pitches}
    for first in range(0, frames, 1024):
        last = min(first + 1024, frames)
        block = padded[first * hop:(last - 1) * hop + n_fft]
        magnitude = np.abs(librosa.stft(block, n_fft=n_fft, win_length=win_length,
                                        hop_length=hop, center=False))
        for pitch, ranges in bands.items():
            traces[pitch][first:last] = np.sqrt(sum(
                weight * np.max(magnitude[lo:hi], axis=0) ** 2 for lo, hi, weight in ranges))
    return {pitch: median_filter(trace, size=3) for pitch, trace in traces.items()}


def review_guitar_releases(notes, waveform, sample_rate):
    """Move offsets to a supported decay boundary. Leave ambiguous ringing in place."""
    if not notes:
        return notes, []
    lanes = defaultdict(list)
    for note in notes:
        lanes[note["midi"]].append(dict(note))
    hop = round(sample_rate * .01)
    frame_seconds = hop / sample_rate
    traces = pitch_envelopes(waveform, sample_rate, hop, lanes)
    changes = []
    for pitch, lane in lanes.items():
        trace = traces[pitch]
        for i, event in enumerate(lane):
            start, end = (round(event[k] / frame_seconds) for k in ("start", "end"))
            head = trace[max(start, 0):min(end, start + 13)]
            if len(head) < 6:
                continue
            reference = np.quantile(head, .8)
            if reference <= 1e-6:
                continue
            following = lane[i + 1]["start"] if i + 1 < len(lane) else len(waveform) / sample_rate
            limit = min(round(following / frame_seconds), end + 13)
            for k in range(start + 8, min(limit, len(trace) - 7)):
                tail = trace[k:k + 7]
                if np.max(tail[2:]) > .24 * reference:
                    continue
                before, after = np.median(trace[k - 6:k]), np.median(tail)
                if before < .33 * reference or after > min(.18 * reference, before / 2.5):
                    continue
                release = k * frame_seconds
                if abs(release - event["end"]) >= .045:
                    changes.append({"midi": pitch, "start": event["start"],
                                    "previous_end": event["end"], "new_end": release})
                    event["end"] = release
                    event.pop("pitch_bends", None)
                break
    return sorted((note for lane in lanes.values() for note in lane),
                  key=lambda note: (note["start"], note["midi"])), changes
