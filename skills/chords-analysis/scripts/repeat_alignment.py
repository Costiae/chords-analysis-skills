"""Find corresponding beats in another performance of the same material."""
from bisect import bisect_left, bisect_right

import numpy as np
from librosa.sequence import dtw


CONTEXT_BEATS = 16
MIN_CONTEXT = 8
MIN_SIMILARITY = .62
MIN_MARGIN = .06


def beat_chroma(wave, rate, beats):
    vectors = np.zeros((len(beats) - 1, 2, 12))
    pitches = np.arange(34, 88)
    frequencies = 440 * 2 ** ((pitches - 69) / 12)
    for index, (left, right) in enumerate(zip(beats, beats[1:])):
        border = .08 * (right - left)
        samples = wave[round((left + border) * rate):round((right - border) * rate)]
        if len(samples) < 3 or np.max(np.abs(samples)) < 1e-5:
            continue
        fft_size = max(8192, 2 ** (len(samples) - 1).bit_length())
        bins = np.round(frequencies * fft_size / rate).astype(int)
        spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples)), n=fft_size))
        power = np.max(spectrum[bins[:, None] + np.arange(-1, 2)], axis=1) ** 1.5
        for band, subset in enumerate((slice(0, 24), slice(24, None))):
            chroma = np.bincount(pitches[subset] % 12, weights=power[subset], minlength=12)
            length = np.linalg.norm(chroma)
            if length:
                vectors[index, band] = chroma / length
    return vectors


def alignment_cost(reference, candidate):
    """Return cost to finish the reference at each beat in the candidate."""
    # Horizontal or vertical moves are legal, with a penalty for stretching a beat.
    cost = 1 - np.einsum("ibk,jbk->ij", reference, candidate) / reference.shape[1]
    return dtw(C=np.maximum(cost, 0), subseq=True, backtrack=False,
               weights_add=np.array([0., .35, .35]))[-1]


def rank_matches(features, query, reference, candidate):
    """Rank candidate anchors with the disputed beats excluded from the fit."""
    first, end = query
    ref_start, ref_end = reference
    target_start, target_end = candidate
    width = end - first
    left = features[max(ref_start, first - CONTEXT_BEATS):first]
    right = features[end:min(ref_end, end + CONTEXT_BEATS)]
    context_length = len(left) + len(right)
    if context_length < MIN_CONTEXT or width < 1 or width > CONTEXT_BEATS:
        return None

    # Each candidate anchor must have a beat on each side for which reference
    # context exists. Unmatched edge context carries a cost in the subsequence fit.
    anchors = np.arange(target_start + bool(len(left)), target_end - width + 1 - bool(len(right)))
    if not anchors.size:
        return None
    target = features[target_start:target_end]
    ranked = []
    for shift in range(-6, 6):
        shifted = np.roll(target, -shift, axis=-1)
        costs = np.zeros(anchors.size)
        if len(left):
            costs += alignment_cost(left, shifted)[anchors - target_start - 1]
        if len(right):
            costs += alignment_cost(right[::-1], shifted[::-1])[target_end - anchors - width - 1]
        ranked.extend((1 - float(cost) / context_length, int(beat), shift)
                      for cost, beat in zip(costs, anchors) if np.isfinite(cost))
    if not ranked:
        return None
    ranked.sort(reverse=True)
    score, beat, shift = ranked[0]
    margin = score - ranked[1][0] if len(ranked) > 1 else 0.
    return {"target_beat_index": beat, "transpose_semitones": shift,
            "context_similarity": round(score, 3), "runner_up_margin": round(margin, 3),
            "context_beats": [len(left), len(right)],
            "status": "matched" if score >= MIN_SIMILARITY and margin >= MIN_MARGIN else "ambiguous"}


def align_occurrences(audio, beats, start, end, reference, candidates):
    """Map an interval inside one occurrence to others on the recording clock."""
    import librosa

    beats = tuple(sorted(set(beats)))
    first = bisect_right(beats, start + .00001) - 1
    last = bisect_left(beats, end - .00001)

    def region(span):
        # Structure boundaries are commonly rounded a few milliseconds away from a beat.
        return (bisect_left(beats, span["start"] - .04),
                min(len(beats) - 1, bisect_right(beats, span["end"] + .04) - 1))

    ref = region(reference)
    if not ref[0] <= first < last <= ref[1]:
        return {"status": "query_outside_complete_beats", "occurrences": []}

    wave, rate = librosa.load(str(audio), sr=11025, mono=True)
    features = beat_chroma(wave, rate, beats)
    items = []
    for candidate in candidates:
        fit = rank_matches(features, (first, last), ref, region(candidate))
        if fit is None:
            items.append({"region": candidate, "status": "insufficient_context"})
            continue
        j = fit.pop("target_beat_index")
        width = last - first
        # Preserve fractional position inside the first and last paired beats.
        left = np.clip((start - beats[first]) / (beats[first + 1] - beats[first]), 0, 1)
        right = np.clip((end - beats[last - 1]) / (beats[last] - beats[last - 1]), 0, 1)
        mapped = [beats[j] + left * (beats[j + 1] - beats[j]),
                  beats[j + width - 1] + right * (beats[j + width] - beats[j + width - 1])]
        target = np.roll(features[j:j + width], -fit["transpose_semitones"], axis=-1)
        # Report local differences separately so they cannot choose the alignment.
        local = np.sum(features[first:last] * target, axis=2)
        items.append(dict(fit, region=candidate, seconds=[float(t) for t in mapped],
                          queried_beats_similarity={"low": round(float(np.mean(local[:, 0])), 3),
                                                    "upper": round(float(np.mean(local[:, 1])), 3)}))
    return {"status": "evaluated", "method": "beat-chroma-subsequence-dtw", "occurrences": items}
