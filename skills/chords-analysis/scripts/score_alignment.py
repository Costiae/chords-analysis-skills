"""Align a score to a recording using chroma, attacks, and optional anchors."""

from bisect import bisect_right
from collections import Counter
from fractions import Fraction

from composition import measures, sounding_notes
from separation import source_id


def performance(score, order=None):
    grid = measures(score)
    if not grid:
        raise ValueError("The score has no measures to align")
    markers = {Fraction(0): 120.0}
    meters = {Fraction(0): [4, 4]}
    for part in reversed(score["parts"]):
        for marker in part.get("markers", []):
            if marker.get("quarter_bpm"):
                markers[Fraction(marker["start_q"])] = marker["quarter_bpm"]
            if marker.get("meter"):
                meters[Fraction(marker["start_q"])] = marker["meter"]
    for bar in grid:
        if bar.get("quarter_bpm"):
            markers[Fraction(bar["start_q"])] = bar["quarter_bpm"]
        if bar.get("meter"):
            meters[Fraction(bar["start_q"])] = bar["meter"]
    marker_times = sorted(markers)
    meter_times = sorted(meters)
    if order is not None:
        by_number = {str(b["number"]): b for b in grid}
        if len(by_number) != len(grid) or not order or any(str(n) not in by_number for n in order):
            raise ValueError("Measure order must list unique written measure labels in the desired playback order")
        playback = [by_number[str(n)] for n in order]
    else:
        playback = grid

    notes = list(sounding_notes(score))
    starts, lengths, bars, events = [], [], [], []
    clock, at = 0.0, Fraction(0)
    occurrences = Counter()
    def seconds(q):
        i = bisect_right(starts, q) - 1
        return lengths[i][0] + float(q - starts[i]) * lengths[i][1]

    for b in playback:
        source = Fraction(b["start_q"])
        span = Fraction(b["duration_q"])
        if span <= 0:
            continue
        end = source + span
        label = str(b["number"])
        occurrences[label] += 1
        meter = meters[meter_times[bisect_right(meter_times, source) - 1]]
        bars.append({"measure": label, "occurrence": occurrences[label], "start_q": str(at),
                     "end_q": str(at + span), "score_start_q": str(source), "meter": meter})
        tempo = markers[marker_times[bisect_right(marker_times, source) - 1]]
        cuts = [source, *(m for m in marker_times if source < m < end), end]
        for left, right in zip(cuts, cuts[1:]):
            tempo = markers.get(left, tempo)
            if tempo <= 0:
                raise ValueError("Score tempo must be positive")
            starts.append(at + left - source)
            lengths.append((clock, 60.0 / tempo))
            clock += float(right - left) * 60.0 / tempo
        for a, z, midi, _, _, _, attack in notes:
            if a < end and z > source:
                events.append((seconds(at + max(a, source) - source), seconds(at + min(z, end) - source),
                               midi, source <= a and attack))
        at += span
    return bars, events, at, clock, seconds


def align_score(score, audio, order=None, anchors=None, max_frames=2400):
    import librosa
    import numpy as np

    bars, events, end_q, score_seconds, nominal_time = performance(score, order)
    if not events or score_seconds <= 0:
        raise ValueError("Alignment needs a score containing pitched notes")
    y, sr = librosa.load(str(audio), sr=22050, mono=True)
    if len(y) < 512 or np.max(np.abs(y)) < 1e-7:
        raise ValueError("Alignment needs a non-silent recording")
    duration = len(y) / sr
    hop = max(384, int(np.ceil(len(y) / max_frames)))
    analysis = np.abs(librosa.stft(y, n_fft=4096, hop_length=hop))
    chroma = librosa.feature.chroma_stft(S=analysis ** 2, sr=sr, n_fft=4096, tuning=0, norm=None, hop_length=hop)
    energy = np.linalg.norm(chroma, axis=0)
    active = energy > max(energy.max() * 0.015, 1e-10)
    chroma[:, ~active] = 0
    chroma = librosa.util.normalize(chroma, axis=0, norm=2)
    flux = np.maximum(0, np.diff(np.log1p(analysis), axis=1, prepend=0)).mean(axis=0)
    flux = np.clip(flux / max(np.quantile(flux, .9), 1e-9), 0, 1)
    # Centered STFT frames map to these actual audio timestamps.
    aud_t = np.arange(chroma.shape[1]) * hop / sr
    ref_t = np.linspace(0, score_seconds, max(2, min(max_frames, chroma.shape[1])))
    ref = np.zeros((12, len(ref_t)), dtype=np.float32)
    attacks = np.zeros(len(ref_t), dtype=np.float32)
    for a, z, midi, attack in events:
        l, r = np.searchsorted(ref_t, [a, z])
        ref[midi % 12, l:max(l + 1, r)] += 1
        if attack and l < len(ref_t):
            attacks[max(0, l - 1):l + 2] = 1
    ref = librosa.util.normalize(ref, axis=0, norm=2)
    anchor_map = {}
    for item in anchors or []:
        q, sec = Fraction(str(item["q"])), float(item["seconds"])
        if q in anchor_map or not (0 <= q <= end_q and 0 <= sec <= duration):
            raise ValueError("Anchors must have unique positions within the score and recording")
        anchor_map[q] = sec
    anchor_map.setdefault(Fraction(0), 0.0)
    anchor_map.setdefault(end_q, duration)
    pairs = sorted(anchor_map.items())
    if any(b[1] <= a[1] for a, b in zip(pairs, pairs[1:])):
        raise ValueError("Anchor times must increase in playback order")
    paths, similarities = [], []
    for (q0, sec0), (q1, sec1) in zip(pairs, pairs[1:]):
        r0, r1 = np.clip(np.searchsorted(ref_t, [nominal_time(q0), nominal_time(q1)]), 0, len(ref_t) - 1)
        a0, a1 = np.clip(np.searchsorted(aud_t, [sec0, sec1]), 0, len(aud_t) - 1)
        ref_slice = ref[:, r0:r1 + 1]
        aud_slice = chroma[:, a0:a1 + 1]
        similarity = (ref_slice.T @ aud_slice).astype(np.float32)
        ref_silent = ~np.any(ref_slice, axis=0)
        similarity[ref_silent[:, None] & ~active[None, a0:a1 + 1]] = 1
        cost = 1 - similarity + .20 * np.abs(attacks[r0:r1 + 1, None] - flux[None, a0:a1 + 1])
        _, path = librosa.sequence.dtw(C=cost, weights_add=np.array([0., .07, .07]))
        paths.append(path + np.array([r0, a0]))
        similarities.extend(similarity[path[:, 0], path[:, 1]].tolist())
    warped = np.concatenate(paths)
    unique, inverse = np.unique(warped[:, 0], return_inverse=True)
    values = np.bincount(inverse, weights=aud_t[warped[:, 1]]) / np.bincount(inverse)
    q_anchors = [(nominal_time(q), sec) for q, sec in pairs]
    score_axis = np.array(sorted(set(ref_t[unique]) | {t for t, _ in q_anchors}))
    audio_axis = np.interp(score_axis, ref_t[unique], values)
    for (left, lo), (right, hi) in zip(q_anchors, q_anchors[1:]):
        mask = (score_axis >= left) & (score_axis <= right)
        audio_axis[mask] = np.clip(audio_axis[mask], lo, hi)
        audio_axis[score_axis == left] = lo
        audio_axis[score_axis == right] = hi

    def aligned(q):
        return round(float(np.interp(nominal_time(Fraction(q)), score_axis, audio_axis)), 4)

    for b in bars:
        b["start_seconds"], b["end_seconds"] = aligned(b["start_q"]), aligned(b["end_q"])
        qs = Fraction(b["start_q"])
        qe = Fraction(b["end_q"])
        n, d = b["meter"]
        unit = Fraction(12 if n > 3 and n % 3 == 0 and d >= 8 else 4, d)
        ticks = (qe - qs) / unit
        b["beat_unit_q"] = str(unit)
        b["beat_anchors"] = [{"q": str(qs + i * unit), "seconds": aligned(qs + i * unit)}
                             for i in range(-(-ticks.numerator // ticks.denominator))]
    return {"schema": "score-alignment-v1", "method": "chroma-attack-dtw", "status": "review-draft",
            "audio": {"file": str(audio.resolve()), "sha256": source_id(audio), "duration_seconds": duration},
            "score_sha256": score.get("source", {}).get("sha256"), "mean_path_similarity": round(float(np.mean(similarities)), 3),
            "anchors": [{"q": str(q), "seconds": sec} for q, sec in pairs], "measures": bars}
