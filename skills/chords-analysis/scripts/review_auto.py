"""Propose source-checked harmony revisions across the recording."""
from bisect import bisect_left, bisect_right
from collections import defaultdict

import numpy as np
from scipy.signal import find_peaks

import harmony as H
from cross_verify import overlapping


def identity(label):
    """Canonical root and quality; retain any bass label separately."""
    root, quality = H.parse_label(label)
    if root is None:
        return None
    if H.canonical_quality(quality) not in H.QUALITY_INTERVALS:
        return None
    try:
        return H.pc_index(root), H.canonical_quality(quality)
    except ValueError:
        return None


def acoustic_profile(samples, rate=11025):
    """Return RMS and pitch evidence from local spectral peaks, before chroma folding."""
    bands = np.zeros((2, 12))
    if len(samples) < int(rate * .15):
        return 0., bands
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    nfft = max(8192, 2 ** (len(samples) - 1).bit_length())
    spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples)), n=nfft))
    peaks, _ = find_peaks(spectrum)
    peaks = peaks[(peaks * rate / nfft >= 45) & (peaks * rate / nfft <= 2200)]
    if not len(peaks):
        return rms, bands
    # Interpolate peak locations and keep the loudest occurrence of each pitch class.
    for peak in peaks[np.argsort(spectrum[peaks])[-25:]]:
        left, center, right = np.log(np.maximum(spectrum[peak - 1:peak + 2], 1e-15))
        curvature = left - 2 * center + right
        offset = .5 * (left - right) / curvature if curvature < -1e-12 else 0.
        midi = 69 + 12 * np.log2((peak + offset) * rate / nfft / 440.)
        if abs(midi - round(midi)) <= .33:
            band, pc = int(midi >= 55), round(midi) % 12
            bands[band, pc] = max(bands[band, pc], spectrum[peak])
    scale = bands.max()
    return rms, bands / scale if scale else bands


def chord_fit(bands, key):
    """Measure chord-tone support with a penalty for competing pitch classes."""
    root, quality = key
    notes = (np.asarray(H.QUALITY_INTERVALS[quality]) + root) % 12
    pitch = bands.max(axis=0)
    essentials = notes if len(notes) < 4 else notes[[0, 1, 3]]
    missing = min(pitch[essentials])
    coverage = pitch[notes].sum() / max(pitch.sum(), 1e-9)
    bass = bands[0, root] / max(bands[0].max(), 1e-9)
    return float(.5 * coverage + .3 * missing + .2 * bass), float(missing), float(bass)


def states_for_span(row, left, right, a, b, bands, rms, loudness_floor, votes, notes):
    base_label = row["label"]
    base = identity(base_label)
    # Keep the existing label as an explicit abstention state.
    states = {base_label: (0., {})}
    if rms < loudness_floor:
        return states
    sources = {}
    for label in dict.fromkeys(votes):
        if identity(label) is not None:
            sources[H.split_slash(label)[0]] = "engine"
    for neighbor in (left, right):
        if neighbor and identity(neighbor["label"]) is not None:
            root, quality = identity(neighbor["label"])
            triad = {"maj7": "maj", "min7": "min", "7": "maj"}.get(quality, quality)
            label = f"{H.pc_name(root, use_flats=True)}:{triad}"
            sources.setdefault(label, "neighbor")
    if right and right["start"] - b <= .08 and identity(right["label"]):
        target, quality = identity(right["label"])
        if quality in {"maj", "min", "maj7", "min7"}:
            for interval in (7, 1):
                sources.setdefault(f"{H.pc_name(target + interval, use_flats=True)}:7", "functional")
    if not sources:
        return states
    if base is not None:
        # Existing named harmony is retained pending review; it still appears as
        # a proposal if the acoustic and source thresholds are met.
        base_score = chord_fit(bands, base)[0]
    else:
        base_score = .55

    sounding = {n["midi"] % 12 for n in notes if min(b, n["end"]) - max(a, n["start"]) >= .10}
    best_by_identity = {}
    for label, origin in sources.items():
        key = identity(label)
        if key == base:
            continue
        root, quality = key
        fit, min_pitch, bass = chord_fit(bands, key)
        tones = {(root + p) % 12 for p in H.QUALITY_INTERVALS[quality]}
        third_or_suspension = (root + H.QUALITY_INTERVALS[quality][1]) % 12
        corroborated = third_or_suspension in sounding and len(tones & sounding) >= 2
        # Both N votes permit only proposals grounded in two evidence forms.
        # A proposed dominant seventh requires its guide tones in the notes.
        if origin == "functional" and not {third_or_suspension, (root + 10) % 12} <= sounding:
            continue
        if min_pitch < (.095 if corroborated else .17) or bass < .52 or fit < .58:
            continue
        if origin != "engine" and notes and not corroborated:
            continue
        score = fit - base_score + (.045 if corroborated else 0)
        if score < .045:
            continue
        old = best_by_identity.get(key)
        if old and old[1] >= score:
            continue
        best_by_identity[key] = (label, score, {"origin": origin, "spectral_fit": round(fit, 3),
                                                "minimum_tone": round(min_pitch, 3),
                                                "bass_support": round(bass, 3),
                                                "note_corroboration": corroborated})
    for label, score, evidence in best_by_identity.values():
        states[label] = (score, evidence)
    return states


def decode(windows):
    """Prefer a coherent sequence without letting transitions force weak edits."""
    previous = None
    layers = []
    for a, b, baseline, states in windows:
        layer = {}
        for label, (benefit, _) in states.items():
            score = benefit * (b - a)
            if previous is None:
                layer[label] = score, None
                continue
            prev_baseline, prev_layer = previous
            def transition(other):
                if identity(other) == identity(label) or (other == prev_baseline and label == baseline):
                    return 0.
                return .035
            best = max(prev_layer, key=lambda other: prev_layer[other][0] - transition(other))
            layer[label] = score + prev_layer[best][0] - transition(best), best
        layers.append(layer)
        previous = baseline, layer
    if not layers:
        return []
    label = max(layers[-1], key=lambda key: layers[-1][key][0])
    sequence = []
    for layer in reversed(layers):
        sequence.append(label)
        label = layer[label][1]
    return sequence[::-1]


def scan(base, wave, grid, ensemble, notes):
    rows = base["chords"]
    duration = min(len(wave) / 11025, base["song"]["duration_sec"])
    beats = grid.get("beats", [])
    engines = ensemble.get("engines", [])
    votes = ensemble.get("intervals", [])
    loudness_floor = max(.0005, np.sqrt(np.mean(np.square(wave, dtype=np.float64))) * .065)
    windows = []
    for i, row in enumerate(rows):
        a, b = row["start"], min(row["end"], duration)
        if b <= a:
            continue
        baseline = row["label"]
        # Beat cuts are useful within long missed regions, while initial chord
        # boundaries already resolve the named-harmony intervals.
        cuts = [a, b]
        if baseline == "N" and b - a >= .8:
            candidates = beats[bisect_right(beats, a + .18):bisect_left(beats, b - .18)]
            if candidates:
                cuts = [a, *candidates, b]
        for left, right in zip(cuts, cuts[1:]):
            states = {baseline: (0., {})}
            local_votes = {vote[name] for vote in overlapping(votes, left, right)
                           if min(right, vote["end"]) - max(left, vote["start"]) >= .25 * (right - left)
                           for name in engines if vote.get(name) is not None}
            conflict = any(identity(label) != identity(baseline) for label in local_votes)
            if right - left >= .18 and (baseline == "N" or conflict or row.get("confidence") == "conflict"):
                # One focused measurement per interval. Limit very long unmetered spans.
                middle = (left + right) * .5
                width = min((right - left) * .43, .25)
                rms, bands = acoustic_profile(wave[round((middle - width) * 11025):
                                                  round((middle + width) * 11025)])
                states = states_for_span(row, rows[i - 1] if i else None,
                                         rows[i + 1] if i + 1 < len(rows) else None,
                                         left, right, bands, rms, loudness_floor,
                                         sorted(local_votes), overlapping(notes, left, right))
            windows.append((left, right, baseline, states))

    cases = []
    alternatives = 0
    for (a, b, baseline, states), label in zip(windows, decode(windows)):
        if len(states) < 2:
            continue
        alternatives += 1
        # Keep the entire list of missing-chord results short enough to audition.
        choices = sorted((v[0], k) for k, v in states.items() if k != baseline)
        top_score, top = choices[-1]
        if label == baseline:
            proposal, status = top, "unresolved"
        else:
            proposal = label
            evidence = states[label][1]
            runner_up = max((s for s, k in choices if k != label), default=0.)
            status = ("apply" if baseline == "N" and .30 <= b - a <= 1.5 and evidence["note_corroboration"]
                      and states[label][0] - runner_up >= .10 else "unresolved")
        stats = states[proposal][1]
        if cases and cases[-1]["label"] == proposal and cases[-1]["status"] == status:
            old = cases[-1]
            if abs(old["end"] - a) < 1e-6 and old["baseline"] == baseline and b - old["start"] <= 3:
                old["end"] = b
                old["measurements"].append(dict(stats, seconds=[a, b]))
                continue
        cases.append({"id": f"auto-{len(cases) + 1}", "start": a, "end": b, "status": status,
                      "baseline": baseline, "label": proposal, "title": f"{baseline} → {proposal}",
                      "judgment": f"候选 {proposal}，" + ("已写入自动试听稿。" if status == "apply" else "保留初判，供试听确认。"),
                      "candidates": [k for s, k in reversed(choices)],
                      "findings": [f"原音和弦匹配 {stats['spectral_fit']:.3f}，低频根音支持 {stats['bass_support']:.3f}。"
                                   + ("转写支持关键音。" if stats["note_corroboration"] else "转写关键音不足。")],
                      "measurements": [dict(stats, seconds=[a, b])]})
    return cases, {"windows_checked": len(windows), "windows_with_candidates": alternatives,
                   "applied_seconds": round(sum(c["end"] - c["start"] for c in cases if c["status"] == "apply"), 3)}


def analyze(path):
    """Run on the matched, on-disk output of the regular analysis pipeline."""
    import librosa
    from pathlib import Path
    from review_publish import read
    from separation import source_id

    path = Path(path).resolve()
    if not path.name.endswith(".chords.json"):
        raise ValueError("Automatic review requires a .chords.json input")
    base = read(path)
    song = base["song"]
    original = Path(song["source_file"])
    sequence_id = song["source_sha256"]
    if source_id(original) != sequence_id:
        raise ValueError("Automatic review requires the fingerprint-matched recording")

    def sidecar(suffix):
        sibling = path.with_name(path.name.removesuffix("chords.json") + suffix)
        if not sibling.is_file():
            return {}
        data = read(sibling)
        file_id = data.get("source_sha256") or data.get("song", {}).get("source_sha256")
        return data if file_id == sequence_id else {}

    grid = sidecar("struct.json")
    ensemble = base.get("ensemble") or {}
    if not ensemble.get("intervals"):
        ensemble = sidecar("raw.json").get("ensemble") or ensemble
    transcribed = sidecar("transcription.json")
    notes = [n for n in transcribed.get("notes", []) if n.get("stem") not in {"drum", "drums"}]
    wave, _ = librosa.load(original, sr=11025, mono=True)
    return scan(base, wave, grid, ensemble, notes)
