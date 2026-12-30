#!/usr/bin/env python3
"""Bar/beat alignment snapping and acoustic repeat-bar chord consistency.

Solves two failure modes in raw frame-level chord recognition:
1. Off-by-one bar assignment when a chord onset lands 40-120ms before a downbeat.
2. Contradictory chord predictions across acoustically identical repeated bars
   (where the same harmonic/bass progression triggers different model argmaxes
   due to slight voicing, pedaling, or window-phase differences).

Design invariants:
- Never merges bars with different meters or bass lines (protects genuine
  reharmonizations such as C -> Am7 or modulations such as Cm -> C#m).
- Uses complete-linkage clustering over mean-centered harmonic chroma, low-band
  bass chroma (C1-B3), beat-aligned temporal chroma, and octave-resolved CQT
  profiles so broadband drums/percussion cannot inflate similarity.
- Preserves within-bar harmonic rhythm by voting per beat slot, and records
  full provenance (`repeat_group`, `repeat_adjusted_from`, `repeat_consistency`).
"""
from __future__ import annotations

import bisect
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

import harmony as H


# ------------------------------------------------------------------ bar/beat snapping

def assign_bar_beat(
    start: float,
    end: float,
    downbeats: Optional[Sequence[float]],
    beats: Optional[Sequence[float]],
    meter_map: Optional[Sequence[dict]] = None,
) -> Tuple[Optional[int], Optional[int], Optional[List[int]]]:
    """Assign (bar, beat, meter_signature) with downbeat/beat boundary snapping.

    If a chord starts slightly before the next downbeat (within min(0.18s, 28%
    of bar duration)) and at least 60% of its duration falls inside that next
    bar, snap it to beat 1 of the next bar instead of dumping it into the tail
    of the previous bar.
    """
    meter_map = meter_map or []
    meter_starts = [item["bar"] for item in meter_map]
    dur = max(0.0, float(end) - float(start))

    if downbeats:
        dbs = [float(t) for t in downbeats]
        n_db = len(dbs)
        med_bar = (
            float(np.median(np.diff(dbs)))
            if n_db >= 2 else 2.0
        )
        i = bisect.bisect_right(dbs, start + 1e-6) - 1
        snapped_downbeat = False

        next_idx = i + 1
        if 0 <= next_idx < n_db and dur > 0.0:
            next_db = dbs[next_idx]
            prev_db = dbs[i] if i >= 0 else max(0.0, next_db - med_bar)
            bar_dur = max(0.2, next_db - prev_db)
            snap_tol = min(0.24, 0.28 * bar_dur)
            gap = next_db - start
            if 0.0 < gap <= snap_tol:
                after_next = dbs[next_idx + 1] if next_idx + 1 < n_db else next_db + med_bar
                ov_next = max(0.0, min(end, after_next) - next_db)
                if ov_next / dur >= 0.60:
                    i = next_idx
                    snapped_downbeat = True

        if i < 0:
            return None, None, None

        bar = i + 1
        bar_start = dbs[i]
        bar_end = dbs[i + 1] if i + 1 < n_db else bar_start + med_bar
        signature = None
        manual_meter = False
        if meter_map:
            change = meter_map[max(0, bisect.bisect_right(meter_starts, bar) - 1)]
            signature = [change["numerator"], change["denominator"]]
            manual_meter = change.get("source") == "manual"

        if snapped_downbeat:
            beat = 1
        elif manual_meter and signature:
            if i + 1 < n_db and bar_end > bar_start:
                fraction = (start - bar_start) / (bar_end - bar_start)
                beat = 1 + int(fraction * signature[0])
            else:
                beat = 1
            beat = min(signature[0], max(1, beat))
        else:
            grid = [float(b) for b in (beats or dbs)]
            first = bisect.bisect_left(grid, bar_start - 1e-6)
            j = bisect.bisect_right(grid, start + 1e-6) - 1
            beat = max(1, j - first + 1)
            # Gentle beat-level snap inside the bar when chord starts slightly before next beat
            if 0 <= j and j + 1 < len(grid) and grid[j + 1] < bar_end - 1e-6 and dur > 0.0:
                beat_dur = max(0.1, grid[j + 1] - grid[j])
                btol = min(0.10, 0.25 * beat_dur)
                bgap = grid[j + 1] - start
                if 0.0 < bgap <= btol:
                    after_beat = grid[j + 2] if j + 2 < len(grid) else bar_end
                    ov_nb = max(0.0, min(end, after_beat) - grid[j + 1])
                    if ov_nb / dur >= 0.60:
                        beat += 1
            if signature:
                beat = min(signature[0], max(1, beat))
        return bar, beat, signature

    if beats:
        grid = [float(b) for b in beats]
        i = bisect.bisect_right(grid, start) - 1
        if i >= 0:
            bar, beat = divmod(i, 4)
            return bar + 1, beat + 1, None
    return None, None, None


# ------------------------------------------------------------------ acoustic bar features

def _centered_unit(vec: np.ndarray, block: int = 12) -> np.ndarray:
    """Mean-center each pitch-class block and L2-normalize the stacked vector."""
    arr = np.asarray(vec, dtype=np.float64).reshape(-1, block).copy()
    arr -= arr.mean(axis=1, keepdims=True)
    flat = arr.reshape(-1)
    norm = float(np.linalg.norm(flat))
    return flat / norm if norm > 1e-9 else np.zeros_like(flat)


def resolve_audio_path(song: dict, outdir: Path, stem: str) -> Optional[Path]:
    """Locate a readable audio file for the track, safe under sandboxed paths."""
    candidates: List[Path] = []
    src = song.get("source_file")
    if src:
        candidates.append(Path(src))
    audio_dir = outdir / "audio"
    for ext in (".recording.mp3", ".recording.wav", ".m4a", ".mp3", ".wav", ".flac"):
        candidates.append(audio_dir / f"{stem}{ext}")
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def extract_bar_features(
    audio_path: Path,
    downbeats: Sequence[float],
    beats: Optional[Sequence[float]],
    duration: float,
) -> List[dict]:
    """Compute mean-centered harmonic, bass, beat-temporal, and octave CQT bar vectors."""
    import librosa

    dbs = [float(t) for t in downbeats]
    if len(dbs) < 2:
        return []

    y, sr = librosa.load(str(audio_path), sr=22050, mono=True)
    if len(y) == 0:
        return []
    dur = float(duration) if duration else len(y) / float(sr)

    # Single 6-octave CQT (C1..B6, 12 bins/oct) gives full chroma, bass chroma, and octave profile.
    cqt = np.abs(librosa.cqt(
        y, sr=sr, fmin=librosa.note_to_hz("C1"),
        n_bins=72, bins_per_octave=12, hop_length=512,
    ))
    times = librosa.frames_to_time(np.arange(cqt.shape[1]), sr=sr, hop_length=512)
    # Log-compress and subtract per-frame median to strip broadband drum/reverb floor.
    log_cqt = np.log1p(10.0 * cqt)
    log_cqt = np.maximum(0.0, log_cqt - np.median(log_cqt, axis=0, keepdims=True))

    full_chroma = np.zeros((12, cqt.shape[1]), dtype=np.float64)
    bass_chroma = np.zeros((12, cqt.shape[1]), dtype=np.float64)
    for octv in range(6):
        band = log_cqt[octv * 12:(octv + 1) * 12]
        full_chroma += band
        if octv < 3:
            bass_chroma += band
    frame_energy = np.sqrt(np.mean(cqt ** 2, axis=0))

    med_bar = float(np.median(np.diff(dbs)))
    spans: List[Tuple[int, float, float]] = []
    if dbs[0] >= 0.75 * med_bar:
        spans.append((0, max(0.0, dbs[0] - med_bar), dbs[0]))
    for i in range(len(dbs)):
        s = dbs[i]
        e = dbs[i + 1] if i + 1 < len(dbs) else min(dur, s + med_bar)
        if e - s >= 0.35 * med_bar:
            spans.append((i + 1, s, e))

    beats_arr = sorted(float(b) for b in (beats or []))
    bars: List[dict] = []
    for bar_num, s, e in spans:
        inner = [b for b in beats_arr if s + 0.08 < b < e - 0.08]
        beat_edges = [s] + inner + [e]
        n_beats = len(beat_edges) - 1

        m_all = (times >= s) & (times < e)
        harm_raw = full_chroma[:, m_all].mean(axis=1) if m_all.any() else np.zeros(12)
        bass_raw = bass_chroma[:, m_all].mean(axis=1) if m_all.any() else np.zeros(12)
        oct_raw = log_cqt[:, m_all].mean(axis=1) if m_all.any() else np.zeros(72)

        temp_slices = []
        for a, b in zip(beat_edges, beat_edges[1:]):
            mb = (times >= a) & (times < b)
            temp_slices.append(full_chroma[:, mb].mean(axis=1) if mb.any() else np.zeros(12))
        temp_vec = _centered_unit(np.concatenate(temp_slices), block=12)

        rms = float(frame_energy[m_all].mean()) if m_all.any() else 0.0
        bars.append({
            "bar": bar_num,
            "start": round(s, 3),
            "end": round(e, 3),
            "beat_edges": [round(t, 3) for t in beat_edges],
            "n_beats": n_beats,
            "harm_vec": _centered_unit(harm_raw, block=12),
            "bass_vec": _centered_unit(bass_raw, block=12),
            "temp_vec": temp_vec,
            "oct_vec": _centered_unit(oct_raw, block=72),
            "rms": rms,
        })
    return bars


# ------------------------------------------------------------------ clustering

def cluster_repeat_bars(bars: Sequence[dict]) -> List[dict]:
    """Complete-linkage grouping of acoustically identical repeated bars.

    Two-tier acceptance protects against reharmonizations and false merges:
    - Tier 1 (phrase-context verified): an adjacent bar pair (i±1, j±1) also
      matches strongly (H>=0.85, B>=0.85), allowing minor upper-melody ornaments
      while strictly locking bass and voicing (H>=0.72, B>=0.85, O>=0.80).
    - Tier 2 (isolated bar identity): requires strong match across all four
      views (H>=0.92, B>=0.90, beat-temporal T>=0.85, O>=0.88).
    """
    n = len(bars)
    if n < 2:
        return []
    pos_rms = [b["rms"] for b in bars if b.get("rms", 0.0) > 0.0]
    med_rms = float(np.median(pos_rms)) if pos_rms else 1.0
    active = [idx for idx, b in enumerate(bars) if b.get("rms", 0.0) >= 0.15 * med_rms]
    active_set = set(active)
    if len(active) < 2:
        return []

    H_mat = np.stack([b["harm_vec"] for b in bars])
    B_mat = np.stack([b["bass_vec"] for b in bars])
    O_mat = np.stack([b["oct_vec"] for b in bars])
    sim_h = H_mat @ H_mat.T
    sim_b = B_mat @ B_mat.T
    sim_o = O_mat @ O_mat.T

    def temp_sim(i: int, j: int) -> float:
        ti, tj = bars[i]["temp_vec"], bars[j]["temp_vec"]
        if len(ti) != len(tj):
            return 0.0
        return float(np.dot(ti, tj))

    def phrase_neighbor_match(i: int, j: int) -> bool:
        for d in (-1, 1):
            ni, nj = i + d, j + d
            if (0 <= ni < n and 0 <= nj < n
                    and ni in active_set and nj in active_set
                    and bars[ni]["n_beats"] == bars[nj]["n_beats"]):
                if (float(sim_h[ni, nj]) >= 0.85 and float(sim_b[ni, nj]) >= 0.85
                        and float(sim_o[ni, nj]) >= 0.85 and temp_sim(ni, nj) >= 0.85):
                    return True
        return False

    pairs: List[Tuple[float, int, int, str]] = []
    for ai in range(len(active)):
        i = active[ai]
        for aj in range(ai + 1, len(active)):
            j = active[aj]
            if bars[i]["n_beats"] != bars[j]["n_beats"]:
                continue
            sh, sb, so = float(sim_h[i, j]), float(sim_b[i, j]), float(sim_o[i, j])
            st = temp_sim(i, j)
            if sh >= 0.92 and sb >= 0.90 and so >= 0.88 and st >= 0.85:
                pairs.append((sh + 0.5 * sb + 0.5 * so + 0.5 * st, i, j, "isolated"))
            elif sh >= 0.72 and sb >= 0.85 and so >= 0.80 and phrase_neighbor_match(i, j):
                pairs.append((sh + 0.5 * sb + 0.5 * so + 0.5 * st, i, j, "phrase"))
    pairs.sort(reverse=True)

    def compat(a: int, b: int) -> bool:
        return (
            bars[a]["n_beats"] == bars[b]["n_beats"]
            and float(sim_h[a, b]) >= 0.88
            and float(sim_b[a, b]) >= 0.88
            and float(sim_o[a, b]) >= 0.86
            and temp_sim(a, b) >= 0.84
        )

    assigned: Dict[int, int] = {}
    groups: List[List[int]] = []
    for _, i, j, _ in pairs:
        gi, gj = assigned.get(i), assigned.get(j)
        if gi is None and gj is None:
            g_idx = len(groups)
            groups.append([i, j])
            assigned[i] = assigned[j] = g_idx
        elif gi is not None and gj is None:
            if all(compat(j, m) for m in groups[gi]):
                groups[gi].append(j)
                assigned[j] = gi
        elif gj is not None and gi is None:
            if all(compat(i, m) for m in groups[gj]):
                groups[gj].append(i)
                assigned[i] = gj
        elif gi != gj:
            if all(compat(a, b) for a in groups[gi] for b in groups[gj]):
                for m in groups[gj]:
                    groups[gi].append(m)
                    assigned[m] = gi
                groups[gj] = []

    out: List[dict] = []
    for g in groups:
        if len(g) >= 2:
            g.sort()
            min_h = min(float(sim_h[a, b]) for k, a in enumerate(g) for b in g[k + 1:])
            min_b = min(float(sim_b[a, b]) for k, a in enumerate(g) for b in g[k + 1:])
            min_o = min(float(sim_o[a, b]) for k, a in enumerate(g) for b in g[k + 1:])
            out.append({
                "members": g,
                "bars": [bars[m]["bar"] for m in g],
                "n_beats": bars[g[0]]["n_beats"],
                "min_harm_sim": round(min_h, 3),
                "min_bass_sim": round(min_b, 3),
                "min_oct_sim": round(min_o, 3),
            })
    out.sort(key=lambda item: item["bars"][0])
    for idx, item in enumerate(out, 1):
        item["id"] = f"R{idx}"
    return out


# ------------------------------------------------------------------ beat-level consensus

def _dominant_in_span(chords: Sequence[dict], start: float, end: float) -> Tuple[str, float]:
    weights: Dict[str, float] = defaultdict(float)
    span = max(1e-6, end - start)
    for c in chords:
        ov = min(c["end"], end) - max(c["start"], start)
        if ov > 0.0:
            weights[c["label"]] += ov
    if not weights:
        return "N", 0.0
    best = max(weights, key=weights.get)
    return best, weights[best] / span


def _ensemble_in_span(ensemble: Optional[dict], start: float, end: float):
    if not ensemble or not ensemble.get("intervals"):
        return None, None, None
    engines = ensemble.get("engines") or []
    secondary = engines[1] if len(engines) >= 2 else None
    span = max(1e-6, end - start)
    root_agr = core_agr = 0.0
    sec_w: Dict[str, float] = defaultdict(float)
    for it in ensemble["intervals"]:
        ov = min(it["end"], end) - max(it["start"], start)
        if ov <= 0.0:
            continue
        if it.get("root_agree"):
            root_agr += ov
        if it.get("agree"):
            core_agr += ov
        if secondary and secondary in it:
            sec_w[it[secondary]] += ov
    sec_lbl = max(sec_w, key=sec_w.get) if sec_w else None
    return root_agr / span, core_agr / span, sec_lbl


def _quality_richness(label: str) -> int:
    _, q = H.parse_label(label)
    if not q:
        return 0
    q = H.canonical_quality(q)
    if q in ("maj", "min"):
        return 1
    return 2


def _apply_slot_overrides(chords: Sequence[dict], overrides: Sequence[dict]) -> List[dict]:
    """Project beat-slot consensus labels onto the chord timeline without tiny edge slivers."""
    if not overrides:
        return [dict(c) for c in chords]

    # Sort overrides and coalesce contiguous overrides targeting the same label & group
    ov_sorted = sorted(overrides, key=lambda o: o["start"])
    merged_ov: List[dict] = []
    for o in ov_sorted:
        if (merged_ov and abs(merged_ov[-1]["end"] - o["start"]) < 0.02
                and merged_ov[-1]["label"] == o["label"]
                and merged_ov[-1]["group"] == o["group"]):
            merged_ov[-1]["end"] = o["end"]
            merged_ov[-1]["raw_labels"].update(o["raw_labels"])
        else:
            merged_ov.append({
                "start": o["start"], "end": o["end"],
                "label": o["label"], "group": o["group"],
                "raw_labels": set(o["raw_labels"]),
            })

    # Collect all cut boundaries from chords and overrides
    cuts = sorted({round(float(c["start"]), 3) for c in chords}
                  | {round(float(c["end"]), 3) for c in chords}
                  | {round(float(o["start"]), 3) for o in merged_ov}
                  | {round(float(o["end"]), 3) for o in merged_ov})

    def chord_at(mid: float) -> Optional[dict]:
        for c in chords:
            if c["start"] <= mid <= c["end"]:
                return c
        return None

    def ov_at(mid: float) -> Optional[dict]:
        for o in merged_ov:
            if o["start"] <= mid <= o["end"]:
                return o
        return None

    pieces: List[dict] = []
    for a, b in zip(cuts, cuts[1:]):
        if b - a <= 1e-4:
            continue
        mid = 0.5 * (a + b)
        base = chord_at(mid)
        ov = ov_at(mid)
        if base is None and ov is None:
            continue
        if ov is not None:
            orig_lbl = base["label"] if base is not None else "N"
            item = {"start": a, "end": b, "label": ov["label"], "repeat_group": ov["group"]}
            if orig_lbl != ov["label"]:
                item["repeat_adjusted_from"] = orig_lbl
        else:
            item = {"start": a, "end": b, "label": base["label"]}
        pieces.append(item)

    # Absorb tiny edge slivers (<0.20s) created right next to an overridden beat boundary
    # when the sliver carries the old replaced label.
    cleaned: List[dict] = []
    i = 0
    while i < len(pieces):
        p = pieces[i]
        dur = p["end"] - p["start"]
        if dur < 0.20 and "repeat_group" not in p:
            nxt = pieces[i + 1] if i + 1 < len(pieces) else None
            prv = cleaned[-1] if cleaned else None
            if nxt and "repeat_adjusted_from" in nxt and p["label"] == nxt["repeat_adjusted_from"]:
                nxt["start"] = p["start"]
                i += 1
                continue
            if prv and "repeat_adjusted_from" in prv and p["label"] == prv["repeat_adjusted_from"]:
                prv["end"] = p["end"]
                i += 1
                continue
        cleaned.append(p)
        i += 1

    # Merge adjacent intervals sharing the same label
    stitched: List[dict] = []
    for p in cleaned:
        if stitched and stitched[-1]["label"] == p["label"]:
            stitched[-1]["end"] = p["end"]
            if "repeat_group" in p and "repeat_group" not in stitched[-1]:
                stitched[-1]["repeat_group"] = p["repeat_group"]
            if "repeat_adjusted_from" in p and "repeat_adjusted_from" not in stitched[-1]:
                stitched[-1]["repeat_adjusted_from"] = p["repeat_adjusted_from"]
        else:
            stitched.append(dict(p))
    return stitched


def reconcile_repeat_bars(
    chords: Sequence[dict],
    bars: Sequence[dict],
    ensemble: Optional[dict] = None,
    *,
    groups: Optional[Sequence[dict]] = None,
    min_consensus_share: float = 0.58,
) -> Tuple[List[dict], dict]:
    """Reconcile chord labels across acoustically identical repeated bars.

    Returns (updated_chords, report_dict).
    """
    if groups is None:
        groups = cluster_repeat_bars(bars)
    if not groups:
        return [dict(c) for c in chords], {
            "bars_analyzed": len(bars),
            "repeat_groups": [],
            "bars_in_groups": 0,
            "bars_adjusted": 0,
            "pre_agreement": None,
            "post_agreement": None,
            "remaining_conflicts": [],
        }

    overrides: List[dict] = []
    group_reports: List[dict] = []
    remaining_conflicts: List[dict] = []
    adjusted_bars: set = set()
    pre_match_slots = 0
    post_match_slots = 0
    total_slots = 0

    for g in groups:
        members = [bars[m] for m in g["members"]]
        n_beats = g["n_beats"]
        consensus_beats: List[str] = []
        group_adjusted: List[int] = []

        for beat_idx in range(n_beats):
            slot_obs = []
            core_weights: Dict[tuple, float] = defaultdict(float)
            label_weights: Dict[tuple, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
            sec_core_counts: Dict[tuple, int] = defaultdict(int)

            for b in members:
                t0, t1 = b["beat_edges"][beat_idx], b["beat_edges"][beat_idx + 1]
                lbl, cov = _dominant_in_span(chords, t0, t1)
                core = H.chord_identity(lbl)
                r_agr, c_agr, sec_lbl = _ensemble_in_span(ensemble, t0, t1)
                base_w = 1.0 if lbl != "N" else 0.35
                w = base_w * (0.5 + 0.5 * cov)
                if r_agr is not None:
                    w *= (1.0 + 0.9 * r_agr + 0.4 * (c_agr or 0.0))
                core_weights[core] += w
                label_weights[core][lbl] += w
                if sec_lbl and sec_lbl != "N":
                    sec_core_counts[H.chord_identity(sec_lbl)] += 1
                slot_obs.append((b, t0, t1, lbl, core, w, r_agr))

            # Secondary-engine tie-breaker: ONLY boosts a root+triad that already appears
            # among the primary engine's predictions in this repeat group.
            if len(core_weights) > 1 and sec_core_counts:
                top_sec_core, top_sec_n = max(sec_core_counts.items(), key=lambda x: x[1])
                sec_share = top_sec_n / len(members)
                if sec_share >= 0.70 and top_sec_core in core_weights:
                    core_weights[top_sec_core] += 1.0 * len(members) * sec_share

            tot_w = sum(core_weights.values()) or 1.0
            win_core = max(core_weights, key=core_weights.get)
            core_share = core_weights[win_core] / tot_w

            # Choose the concrete chord quality within the winning root+triad.
            cands = label_weights[win_core]
            win_core_w = sum(cands.values()) or 1.0
            sorted_cands = sorted(
                cands.items(),
                key=lambda kv: (kv[1], _quality_richness(kv[0])),
                reverse=True,
            )
            win_lbl = sorted_cands[0][0]
            if len(sorted_cands) >= 2:
                top_lbl, top_w = sorted_cands[0]
                sec_l, sec_w = sorted_cands[1]
                # Preserve consistent extensions (e.g. min7/maj7/7) if nearly tied with bare triad
                if (_quality_richness(sec_l) > _quality_richness(top_lbl)
                        and sec_w >= 0.45 * win_core_w and sec_w >= 0.85 * top_w):
                    win_lbl = sec_l

            consensus_beats.append(win_lbl)

            total_slots += len(members)
            for b, t0, t1, lbl, core, _, _ in slot_obs:
                if core == win_core:
                    pre_match_slots += 1

            distinct_cores = {obs[4] for obs in slot_obs}
            if core_share >= min_consensus_share:
                for b, t0, t1, lbl, core, _, _ in slot_obs:
                    post_match_slots += 1
                    # Also smooth sub-beat micro-flickers inside an overridden/consistent repeat slot
                    _, cov = _dominant_in_span(chords, t0, t1)
                    if lbl != win_lbl or cov < 0.85:
                        overrides.append({
                            "start": t0, "end": t1,
                            "label": win_lbl, "group": g["id"],
                            "raw_labels": {lbl},
                        })
                        if lbl != win_lbl:
                            adjusted_bars.add(b["bar"])
                            if b["bar"] not in group_adjusted:
                                group_adjusted.append(b["bar"])
            else:
                for obs in slot_obs:
                    if obs[4] == win_core:
                        post_match_slots += 1
                if len(distinct_cores) > 1:
                    remaining_conflicts.append({
                        "group": g["id"],
                        "bars": g["bars"],
                        "beat": beat_idx + 1,
                        "consensus_share": round(core_share, 3),
                        "observed": {str(obs[0]["bar"]): obs[3] for obs in slot_obs},
                    })

        # Deduplicate consecutive identical beat consensus labels for compact summary
        compact_consensus = []
        for lbl in consensus_beats:
            if not compact_consensus or compact_consensus[-1] != lbl:
                compact_consensus.append(lbl)
        group_reports.append({
            "id": g["id"],
            "bars": g["bars"],
            "min_harm_sim": g["min_harm_sim"],
            "min_bass_sim": g["min_bass_sim"],
            "min_oct_sim": g["min_oct_sim"],
            "consensus": compact_consensus,
            "adjusted_bars": sorted(group_adjusted),
        })

    updated = _apply_slot_overrides(chords, overrides)
    report = {
        "bars_analyzed": len(bars),
        "repeat_groups": group_reports,
        "bars_in_groups": sum(len(g["bars"]) for g in group_reports),
        "bars_adjusted": len(adjusted_bars),
        "pre_agreement": round(pre_match_slots / total_slots, 3) if total_slots else None,
        "post_agreement": round(post_match_slots / total_slots, 3) if total_slots else None,
        "remaining_conflicts": remaining_conflicts,
    }
    return updated, report
