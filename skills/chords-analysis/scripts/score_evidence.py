"""Compare measured voice and transcribed pitches on the recording clock."""
import json
import math
from collections import defaultdict

import numpy as np

from harmony import QUALITY_INTERVALS, canonical_quality, parse_label, pc_index, pc_name, split_slash
from separation import read_separation

RATE = 8000


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def transcription_for(chords, digest):
    if not digest:
        return None
    path = chords.with_name(chords.name.replace(".chords.json", ".transcription.json"))
    if path.is_file():
        doc = read(path)
        if doc.get("source_sha256") == digest:
            return doc
    return None


def voice_track(chords, transcription):
    model = transcription.get("stems", {}).get("vocals", {}).get("model")
    manifests = transcription.get("separations", {})
    if model not in manifests:
        return None
    cache = read_separation(chords.parent / manifests[model])
    if cache and cache[0].get("source_sha256") == transcription["source_sha256"]:
        return cache[1].get("vocals")
    return None


def voice_residual(samples, rate, notes, origin=0.):
    """Report stable, audible pitches absent from concurrent transcription events."""
    from scipy.signal import find_peaks, resample_poly

    divisor = math.gcd(rate, RATE)
    wave = resample_poly(samples, RATE // divisor, rate // divisor)
    frame, hop = 480, 80  # 60 ms at 10 ms intervals
    count = max(0, (len(wave) - frame) // hop + 1)
    times = origin + (np.arange(count) * hop + frame / 2) / RATE
    measured = np.full(count, -1)
    lags = np.arange(1, 102)  # roughly 80–1000 Hz after peak filtering
    for index in range(count):
        window = wave[index * hop:index * hop + frame].astype(float)
        window -= window.mean()
        if np.mean(window * window) < 10 ** (-38 / 10):
            continue
        energy = np.r_[0., np.cumsum(window * window)]
        corr = np.correlate(window, window, mode="full")[frame - 1:]
        normalized = corr[lags] / np.maximum(1e-12, np.sqrt(energy[frame - lags] * (energy[-1] - energy[lags])))
        peaks = find_peaks(normalized)[0]
        peaks = peaks[(lags[peaks] >= 8) & (normalized[peaks] >= .85)]
        if peaks.size:
            selected = peaks[normalized[peaks] >= .93 * normalized[peaks].max()][0]
            midi = 69 + 12 * np.log2(RATE / lags[selected] / 440)
            if abs(midi - round(midi)) <= .35:
                measured[index] = round(midi)

    residual = measured.copy()
    for note in notes:
        a, b = times.searchsorted([note["start"], note["end"]])
        window = residual[a:b]
        window[window == note["midi"]] = -1
    changes = np.r_[0, np.flatnonzero(np.diff(residual)) + 1, count]
    rows = []
    for a, b in zip(changes, changes[1:]):
        if b - a < 10 or residual[a] < 0:
            continue
        start, end = round(times[a] - .005, 3), round(times[b - 1] + .005, 3)
        competing = {n["midi"] for n in notes
                     if min(n["end"], end) - max(n["start"], start) >= .05}
        rows.append({"start": start, "end": end, "midi": int(residual[a]),
                     "written_midi": sorted(competing)})
    return rows


def voice_check(chords, transcription, span=None):
    import soundfile as sf

    stem = voice_track(chords, transcription)
    if stem is None:
        return {"status": "vocal_stem_unavailable", "rows": []}
    notes = [n for n in transcription["notes"] if n.get("stem") == "vocals"]
    if not notes:
        return {"status": "vocal_transcription_unavailable", "rows": []}
    with sf.SoundFile(stem) as audio:
        rate = audio.samplerate
        if span:
            start = min(len(audio), max(0, int((span[0] - .15) * rate)))
            end = min(len(audio), math.ceil((span[1] + .15) * rate))
            audio.seek(start)
        else:
            start, end = 0, len(audio)
        wave = audio.read(max(0, end - start), dtype="float32", always_2d=True)
    rows = voice_residual(wave.mean(axis=1), rate, notes, origin=start / rate) if wave.size else []
    if span:
        rows = [row for row in rows if row["start"] < span[1] and row["end"] > span[0]]
    return {"status": "measured", "method": "vocal_stem_periodicity",
            "input_model": transcription["stems"]["vocals"]["model"], "rows": rows}


# Limit the initial vocabulary to structures for which we can require every distinct tone.
SYMBOLIC_QUALITIES = ("maj", "min", "sus2", "sus4", "dim", "aug", "7", "maj7", "min7", "hdim7", "dim7", "7#5", "7b5")


def chord_components(label):
    root, quality = parse_label(label)
    _, bass = split_slash(label)
    try:
        return pc_index(root), canonical_quality(quality), pc_index(bass or root)
    except ValueError:
        return None


def compare_harmony(first, repeat, transpose):
    """Compare chord components in an aligned span after undoing transposition."""
    def components(rows, shift):
        values = set()
        for row in rows:
            value = chord_components(row["label"])
            if value is not None:
                root, quality, low = value
                values.add(((root - shift) % 12, quality, (low - shift) % 12))
        return values

    a, b = components(first, 0), components(repeat, transpose)
    if not a or not b:
        return {"status": "insufficient_chord_estimates"}
    return {"status": "estimated",
            "same_roots": {v[0] for v in a} == {v[0] for v in b},
            "same_root_and_quality": {v[:2] for v in a} == {v[:2] for v in b},
            "same_root_quality_and_bass": a == b}


def symbolic_candidates(notes, start, end):
    """Rank chord shapes by transcribed accompaniment occupancy, without audio chords."""
    changes = defaultdict(list)
    bass = defaultdict(list)
    for note in notes:
        stem = note.get("stem", "mix")
        if stem in {"drums", "vocals", "backing_vocals"}:
            continue
        a, b = max(start, note["start"]), min(end, note["end"])
        if b <= a:
            continue
        pitch = note["midi"] % 12
        changes[a].append((pitch, 1))
        changes[b].append((pitch, -1))
        if stem == "bass":
            bass[pitch].append((a, b))

    def coverage(spans):
        cursor, held = start, 0.
        for a, b in sorted(spans):
            held += max(0., b - max(a, cursor))
            cursor = max(b, cursor)
        return held / (end - start)

    # Split at note boundaries so three sequential melody notes cannot supply a chord.
    boundaries = sorted(changes)
    active = defaultdict(int)
    frames = defaultdict(float)
    scores = defaultdict(float)
    for a, b in zip(boundaries, boundaries[1:]):
        for pitch, delta in changes[a]:
            active[pitch] += delta
        sounding = frozenset(pc for pc, count in active.items() if count > 0)
        share = (b - a) / (end - start)
        frames[sounding] += share
        for pc in sounding:
            scores[pc] += share
    bass = {pitch: coverage(spans) for pitch, spans in bass.items()}
    low = max(bass, key=bass.get) if bass else None
    if low is not None and bass[low] < .35:
        low = None
    candidates = []
    full = sum(scores.values())
    for root in range(12):
        for quality in SYMBOLIC_QUALITIES:
            tones = {(root + i) % 12 for i in QUALITY_INTERVALS[quality]}
            weights = [scores.get(pc, 0.) for pc in tones]
            if min(weights) < .22:
                continue
            concurrent = sum(share for sounding, share in frames.items() if tones <= sounding)
            if concurrent < .16:
                continue
            fit = sum(weights) / full + .13 * concurrent + .10 * (low == root)
            label = f"{pc_name(root)}:{quality}"
            if low in tones and low != root:
                label += "/" + pc_name(low)
            candidates.append({"label": label, "fit": round(fit, 3),
                               "tones": [pc_name(pc) for pc in sorted(tones)],
                               "outside_tones": [pc_name(pc) for pc in sorted(scores.keys() - tones)
                                                 if scores[pc] >= .22]})
    return sorted(candidates, key=lambda row: -row["fit"])[:3]


def step_motion(notes, chord_rows, start, end):
    """Report out-of-chord voice notes followed by a step into a chord tone."""
    notes = sorted(notes, key=lambda note: (note["start"], note["midi"]))
    result = []
    for first, last in zip(notes, notes[1:]):
        if not start <= first["start"] < last["start"] < end:
            continue
        if last["start"] - first["end"] > .16 or last["start"] < first["end"] - .03:
            continue
        distance = last["midi"] - first["midi"]
        if abs(distance) not in {1, 2}:
            continue
        row = next((c for c in chord_rows if c["start"] <= first["start"] < last["start"] < c["end"]), None)
        if not row:
            continue
        root, quality = parse_label(row["label"])
        intervals = QUALITY_INTERVALS.get(canonical_quality(quality))
        if not root or not intervals:
            continue
        try:
            tonic = pc_index(root)
        except ValueError:
            continue
        first_interval, last_interval = ((note["midi"] - tonic) % 12 for note in (first, last))
        if first_interval in intervals or last_interval not in intervals:
            continue
        result.append({"start": first["start"], "resolution": last["start"],
                       "midi": [first["midi"], last["midi"]], "label": row["label"],
                       "kind": "four_to_three" if first_interval == 5 and last_interval in {3, 4}
                       else "step_into_chord"})
    return result


def model_candidates(chords, digest, start, end, transcription):
    path = chords.with_name(chords.name.replace(".chords.json", ".bachi.json"))
    if not digest or not transcription or not path.is_file():
        return []
    from separation import source_id

    note_file = chords.with_name(chords.name.replace(".chords.json", ".transcription.json"))
    data = read(path)
    structure = chords.with_name(chords.name.replace(".chords.json", ".struct.json"))
    if (data.get("source_sha256") != digest or data.get("transcription_sha256") != source_id(note_file)
            or not structure.is_file() or data.get("structure_sha256") != source_id(structure)):
        return []
    return [row for row in data["rows"] if row["start"] < end and row["end"] > start]
