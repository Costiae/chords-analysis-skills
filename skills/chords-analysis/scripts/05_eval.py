#!/usr/bin/env python3
"""Step 5: 和弦识别精度评估(含斜杠低音/转位、边界容差 F1、错误类型拆解与多片段基准)。

用法:
  # 单曲评估(兼容旧 CLI)
  python 05_eval.py <pred.chords.json|pred.lab> <reference.lab> \
      [--vocab majmin|triad|mirex] [--boundary-tol 0.25] [--markdown report.md]

  # 多片段/多曲目评测清单(含按曲目、按 split/style 分组与错误拆解)
  python 05_eval.py --manifest benchmark.json --out out/eval.json [--markdown out/eval.md]

参考标注格式: MIREX .lab, 每行 `起始秒 结束秒 标签`(支持音名斜杠 C:maj/E 或 Harte 音级 C:maj/3)。
"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).parent))

import harmony as H
from pipeline_io import atomic_write_json, atomic_write_text

EVAL_SCHEMA = "chord-eval-v2"
EVAL_SET_SCHEMA = "chord-eval-set-v1"

LETTER_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
SEMI_TO_HARTE_DEGREE = {
    0: "1", 1: "b2", 2: "2", 3: "b3", 4: "3", 5: "4",
    6: "b5", 7: "5", 8: "b6", 9: "6", 10: "b7", 11: "7",
}
HARTE_DEGREE_TO_SEMI = {
    "1": 0, "#1": 1, "b2": 1, "2": 2, "#2": 3, "b3": 3, "3": 4,
    "4": 5, "#4": 6, "b5": 6, "5": 7, "#5": 8, "b6": 8, "6": 9,
    "bb7": 9, "#6": 10, "b7": 10, "7": 11,
    "b9": 1, "9": 2, "#9": 3, "11": 5, "#11": 6, "b13": 8, "13": 9,
}
MIR_EVAL_QUALITY = {
    "6": "maj6", "maj6": "maj6", "min6": "min6", "m6": "min6",
    "sus": "sus4", "sus4": "sus4", "sus2": "sus2",
    "hdim": "hdim7", "hdim7": "hdim7", "dim7": "dim7", "dim": "dim", "aug": "aug",
    "maj": "maj", "min": "min", "7": "7", "maj7": "maj7", "min7": "min7",
    "minmaj": "minmaj7", "minmaj7": "minmaj7",
    "9": "9", "maj9": "maj9", "min9": "min9",
    "11": "11", "min11": "min11", "13": "13", "maj13": "maj13", "min13": "min13",
    "7b9": "7(b9)", "7#9": "7(#9)", "7#11": "7(#11)", "7b13": "7(b13)",
    "7b5": "7(b5)", "7#5": "7(#5)", "aug7": "7(#5)",
    "maj7#11": "maj7(#11)", "maj7#5": "maj7(#5)",
    "7sus4": "sus4(b7)", "add9": "maj(9)", "madd9": "min(9)", "6/9": "maj6(9)",
}
NOTE_RE = re.compile(r"^([A-Ga-g])([#b♯♭]{0,2})$")


def parse_pitch_class(name: str) -> Optional[int]:
    """Parse any note name including enharmonics (E#, Fb, B#, Cb, ##, bb) to 0..11."""
    m = NOTE_RE.match(name.strip())
    if not m:
        return None
    pc = LETTER_PC[m.group(1).upper()]
    for ch in m.group(2):
        if ch in "#♯":
            pc += 1
        elif ch in "b♭":
            pc -= 1
    return pc % 12


def split_chord_slash(label: str) -> Tuple[str, Optional[str]]:
    """Split trailing /bass whether written as a note name (/E, /E#) or Harte degree (/3, /b7)."""
    if "/" not in label:
        return label, None
    body, tail = label.rsplit("/", 1)
    # Keep 6/9 quality intact (e.g. C:6/9)
    if body.endswith(":6") and tail == "9":
        return label, None
    if parse_pitch_class(tail) is not None or tail in HARTE_DEGREE_TO_SEMI:
        return body, tail
    return label, None


def parse_chord_label(label: str) -> Dict[str, Any]:
    """Parse a chord label into root_pc, canonical quality, bass_pc, inversion flag, and Harte string."""
    raw = (label or "").strip()
    if not raw or raw in ("N", "X"):
        return {
            "raw": raw or "N",
            "is_no_chord": True,
            "root_pc": None,
            "quality": "N",
            "bass_pc": None,
            "is_inversion": False,
            "harte": "N",
        }
    body, bass_token = split_chord_slash(raw)
    if ":" in body:
        root_str, qual_str = body.split(":", 1)
    else:
        root_str, qual_str = body, "maj"
    root_pc = parse_pitch_class(root_str)
    if root_pc is None:
        return {
            "raw": raw,
            "is_no_chord": True,
            "root_pc": None,
            "quality": "N",
            "bass_pc": None,
            "is_inversion": False,
            "harte": "N",
        }
    canonical_q = H.canonical_quality(qual_str.strip() or "maj")
    mir_q = MIR_EVAL_QUALITY.get(canonical_q, canonical_q)

    bass_pc = root_pc
    harte_bass = None
    if bass_token:
        b_pc = parse_pitch_class(bass_token)
        if b_pc is not None:
            bass_pc = b_pc
            semi = (bass_pc - root_pc) % 12
            if semi != 0:
                harte_bass = SEMI_TO_HARTE_DEGREE[semi]
        elif bass_token in HARTE_DEGREE_TO_SEMI:
            semi = HARTE_DEGREE_TO_SEMI[bass_token]
            bass_pc = (root_pc + semi) % 12
            if semi != 0:
                harte_bass = bass_token

    root_harte = H.PC_SHARP[root_pc]
    harte = f"{root_harte}:{mir_q}" + (f"/{harte_bass}" if harte_bass else "")
    return {
        "raw": raw,
        "is_no_chord": False,
        "root_pc": root_pc,
        "quality": canonical_q,
        "bass_pc": bass_pc,
        "is_inversion": bass_pc != root_pc,
        "harte": harte,
    }


def _third_polarity(quality: str) -> Optional[str]:
    """Return 'maj' or 'min' when the chord quality has an unambiguous 3rd, else None."""
    intervals = H.CORE_INTERVALS.get(quality) or H.QUALITY_INTERVALS.get(quality)
    if not intervals:
        return None
    has_maj3 = 4 in intervals
    has_min3 = 3 in intervals
    if has_maj3 and not has_min3:
        return "maj"
    if has_min3 and not has_maj3:
        return "min"
    return None


def classify_chord_pair(ref_info: Dict[str, Any], est_info: Dict[str, Any]) -> str:
    """Classify a reference/estimate chord pair into one of 7 mutually exclusive buckets."""
    if ref_info["is_no_chord"] and est_info["is_no_chord"]:
        return "exact_match"
    if not ref_info["is_no_chord"] and est_info["is_no_chord"]:
        return "missed_chord"
    if ref_info["is_no_chord"] and not est_info["is_no_chord"]:
        return "false_fill"
    if ref_info["root_pc"] != est_info["root_pc"]:
        return "root_error"
    if ref_info["quality"] != est_info["quality"]:
        rp = _third_polarity(ref_info["quality"])
        ep = _third_polarity(est_info["quality"])
        if rp and ep and rp != ep:
            return "third_flip"
        return "quality_extension_error"
    if ref_info["bass_pc"] != est_info["bass_pc"]:
        return "bass_only_error"
    return "exact_match"


def load_lab(path: Path) -> Tuple[List[float], List[float], List[str]]:
    starts, ends, labels = [], [], []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t") if "\t" in line else line.split()
        if len(parts) < 3:
            continue
        try:
            s, e = float(parts[0]), float(parts[1])
        except ValueError:
            continue
        if e <= s:
            continue
        starts.append(s)
        ends.append(e)
        labels.append(parts[2])
    return starts, ends, labels


def load_chord_annotations(path: Path) -> Tuple[List[float], List[float], List[str]]:
    if path.suffix.lower() == ".json":
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        chords = doc.get("chords") or []
        starts, ends, labels = [], [], []
        for c in chords:
            s, e = float(c["start"]), float(c["end"])
            if e <= s:
                continue
            starts.append(s)
            ends.append(e)
            labels.append(str(c["label"]))
        return starts, ends, labels
    return load_lab(path)


def load_beats(path: Path, key: str = "beats") -> List[float]:
    if path.suffix.lower() == ".json":
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(doc, list):
            return sorted(float(x) for x in doc)
        return sorted(float(x) for x in (doc.get(key) or []))
    values = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        token = line.split()[0]
        try:
            values.append(float(token))
        except ValueError:
            continue
    return sorted(values)


def _merge_adjacent(starts: Sequence[float], ends: Sequence[float],
                    labels: Sequence[str]) -> List[Tuple[float, float, str]]:
    merged: List[Tuple[float, float, str]] = []
    for s, e, lab in zip(starts, ends, labels):
        if e <= s:
            continue
        if merged and abs(merged[-1][1] - s) <= 1e-4 and merged[-1][2] == lab:
            merged[-1] = (merged[-1][0], e, lab)
        else:
            merged.append((s, e, lab))
    return merged


def _interior_boundaries(segments: Sequence[Tuple[float, float, str]]) -> List[float]:
    if len(segments) <= 1:
        return []
    return [float(segments[i][1]) for i in range(len(segments) - 1)]


def evaluate_boundaries(ref_starts: Sequence[float], ref_ends: Sequence[float], ref_labels: Sequence[str],
                        est_starts: Sequence[float], est_ends: Sequence[float], est_labels: Sequence[str],
                        tolerance: float = 0.25) -> Dict[str, Any]:
    """Compute 1-to-1 chord-change boundary precision/recall/F1 within tolerance seconds."""
    ref_harte = [parse_chord_label(l)["harte"] for l in ref_labels]
    est_harte = [parse_chord_label(l)["harte"] for l in est_labels]
    ref_b = _interior_boundaries(_merge_adjacent(ref_starts, ref_ends, ref_harte))
    est_b = _interior_boundaries(_merge_adjacent(est_starts, est_ends, est_harte))

    i = j = 0
    errors = []
    while i < len(ref_b) and j < len(est_b):
        diff = est_b[j] - ref_b[i]
        if abs(diff) <= tolerance:
            errors.append(abs(diff))
            i += 1
            j += 1
        elif est_b[j] < ref_b[i] - tolerance:
            j += 1
        else:
            i += 1

    matched = len(errors)
    prec = matched / len(est_b) if est_b else (1.0 if not ref_b else 0.0)
    rec = matched / len(ref_b) if ref_b else (1.0 if not est_b else 0.0)
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
    median_ms = round(float(sorted(errors)[matched // 2] * 1000.0), 1) if matched else None
    return {
        "tolerance_sec": round(float(tolerance), 4),
        "ref_count": len(ref_b),
        "est_count": len(est_b),
        "matched": matched,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "median_abs_error_ms": median_ms,
    }


def _label_at(rows: Sequence[Tuple[float, float, Dict[str, Any]]], t: float) -> Dict[str, Any]:
    for s, e, info in rows:
        if s <= t < e:
            return info
    return parse_chord_label("N")


def evaluate_timeline_details(ref_starts: Sequence[float], ref_ends: Sequence[float], ref_labels: Sequence[str],
                              est_starts: Sequence[float], est_ends: Sequence[float], est_labels: Sequence[str],
                              top_errors: int = 10) -> Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    """Compute exact union-grid slash-bass metrics, error-type breakdown, and top error spans."""
    ref_rows = [(float(s), float(e), parse_chord_label(l)) for s, e, l in zip(ref_starts, ref_ends, ref_labels) if e > s]
    est_rows = [(float(s), float(e), parse_chord_label(l)) for s, e, l in zip(est_starts, est_ends, est_labels) if e > s]
    if not ref_rows:
        empty_bass = {
            "pitched_ref_seconds": 0.0, "bass_pc_accuracy": 0.0,
            "inversion_ref_seconds": 0.0, "inversion_est_seconds": 0.0,
            "inversion_correct_seconds": 0.0, "inversion_accuracy": None,
            "inversion_precision": None, "inversion_f1": None,
        }
        empty_err = {
            "annotated_seconds": 0.0, "exact_match_seconds": 0.0, "exact_match_ratio": 0.0,
            "missed_chord_seconds": 0.0, "false_fill_seconds": 0.0,
            "root_error_seconds": 0.0, "third_flip_seconds": 0.0,
            "quality_extension_error_seconds": 0.0, "bass_only_error_seconds": 0.0,
        }
        return empty_bass, empty_err, []

    ref_min = min(r[0] for r in ref_rows)
    ref_max = max(r[1] for r in ref_rows)
    cuts = {ref_min, ref_max}
    for s, e, _ in ref_rows:
        cuts.add(s)
        cuts.add(e)
    for s, e, _ in est_rows:
        if ref_min <= s <= ref_max:
            cuts.add(s)
        if ref_min <= e <= ref_max:
            cuts.add(e)
    points = sorted(cuts)

    buckets = defaultdict(float)
    pitched_ref_sec = bass_match_sec = 0.0
    inv_ref_sec = inv_est_sec = inv_ok_sec = 0.0
    annotated_sec = 0.0
    error_spans: List[Dict[str, Any]] = []

    for a, b in zip(points, points[1:]):
        dur = b - a
        if dur <= 1e-9:
            continue
        mid = 0.5 * (a + b)
        # Only score intervals covered by the reference annotation
        ref_info = None
        for s, e, info in ref_rows:
            if s <= mid < e:
                ref_info = info
                break
        if ref_info is None:
            continue
        est_info = _label_at(est_rows, mid)
        annotated_sec += dur
        cat = classify_chord_pair(ref_info, est_info)
        buckets[cat] += dur

        if not ref_info["is_no_chord"]:
            pitched_ref_sec += dur
            if not est_info["is_no_chord"] and est_info["bass_pc"] == ref_info["bass_pc"]:
                bass_match_sec += dur
        if ref_info["is_inversion"]:
            inv_ref_sec += dur
        if est_info["is_inversion"]:
            inv_est_sec += dur
        if ref_info["is_inversion"] and est_info["is_inversion"] and est_info["bass_pc"] == ref_info["bass_pc"]:
            inv_ok_sec += dur

        if cat != "exact_match":
            if (error_spans and abs(error_spans[-1]["end"] - a) <= 1e-4
                    and error_spans[-1]["category"] == cat
                    and error_spans[-1]["ref"] == ref_info["raw"]
                    and error_spans[-1]["est"] == est_info["raw"]):
                error_spans[-1]["end"] = b
                error_spans[-1]["duration"] = round(b - error_spans[-1]["start"], 4)
            else:
                error_spans.append({
                    "start": round(a, 4),
                    "end": round(b, 4),
                    "duration": round(dur, 4),
                    "ref": ref_info["raw"],
                    "est": est_info["raw"],
                    "category": cat,
                })

    inv_acc = round(inv_ok_sec / inv_ref_sec, 4) if inv_ref_sec > 0 else None
    inv_prec = round(inv_ok_sec / inv_est_sec, 4) if inv_est_sec > 0 else None
    inv_f1 = (round(2 * inv_prec * inv_acc / (inv_prec + inv_acc), 4)
              if (inv_acc is not None and inv_prec is not None and (inv_acc + inv_prec) > 0)
              else (0.0 if (inv_acc is not None and inv_prec is not None) else None))
    bass_metrics = {
        "pitched_ref_seconds": round(pitched_ref_sec, 4),
        "bass_pc_accuracy": round(bass_match_sec / pitched_ref_sec, 4) if pitched_ref_sec > 0 else None,
        "inversion_ref_seconds": round(inv_ref_sec, 4),
        "inversion_est_seconds": round(inv_est_sec, 4),
        "inversion_correct_seconds": round(inv_ok_sec, 4),
        "inversion_accuracy": inv_acc,
        "inversion_precision": inv_prec,
        "inversion_f1": inv_f1,
    }
    error_breakdown = {
        "annotated_seconds": round(annotated_sec, 4),
        "exact_match_seconds": round(buckets["exact_match"], 4),
        "exact_match_ratio": round(buckets["exact_match"] / annotated_sec, 4) if annotated_sec > 0 else 0.0,
        "missed_chord_seconds": round(buckets["missed_chord"], 4),
        "false_fill_seconds": round(buckets["false_fill"], 4),
        "root_error_seconds": round(buckets["root_error"], 4),
        "third_flip_seconds": round(buckets["third_flip"], 4),
        "quality_extension_error_seconds": round(buckets["quality_extension_error"], 4),
        "bass_only_error_seconds": round(buckets["bass_only_error"], 4),
    }
    error_spans.sort(key=lambda item: (-item["duration"], item["start"]))
    return bass_metrics, error_breakdown, error_spans[:top_errors]


def evaluate_pair(ref_starts: Sequence[float], ref_ends: Sequence[float], ref_labels: Sequence[str],
                  est_starts: Sequence[float], est_ends: Sequence[float], est_labels: Sequence[str],
                  *, vocab: str = "mirex", boundary_tol: float = 0.25,
                  top_errors: int = 10,
                  beats_ref: Optional[Sequence[float]] = None,
                  beats_pred: Optional[Sequence[float]] = None) -> Dict[str, Any]:
    import mir_eval
    import numpy as np

    ref_harte = [parse_chord_label(l)["harte"] for l in ref_labels]
    est_harte = [parse_chord_label(l)["harte"] for l in est_labels]
    ref_intervals = np.array([ref_starts, ref_ends], dtype=float).T
    est_intervals = np.array([est_starts, est_ends], dtype=float).T

    raw_scores = mir_eval.chord.evaluate(
        ref_intervals, ref_harte, est_intervals, est_harte,
        reduce_to_triadic=(vocab != "majmin"),
    )
    scores = {k: round(float(v), 4) for k, v in raw_scores.items()}
    bass_metrics, error_breakdown, top_spans = evaluate_timeline_details(
        ref_starts, ref_ends, ref_labels, est_starts, est_ends, est_labels, top_errors=top_errors)
    boundary_metrics = evaluate_boundaries(
        ref_starts, ref_ends, ref_labels, est_starts, est_ends, est_labels, tolerance=boundary_tol)

    payload: Dict[str, Any] = {
        "schema": EVAL_SCHEMA,
        "vocab": vocab,
        "scores": scores,
        "bass_metrics": bass_metrics,
        "boundary_metrics": boundary_metrics,
        "error_breakdown": error_breakdown,
        "top_error_spans": top_spans,
    }
    if beats_ref is not None and beats_pred is not None:
        br = np.asarray(beats_ref, dtype=float)
        bp = np.asarray(beats_pred, dtype=float)
        beat_f1 = float(mir_eval.beat.f_measure(br, bp, f_measure_threshold=0.07)) if (len(br) and len(bp)) else 0.0
        payload["beat_metrics"] = {
            "tolerance_sec": 0.07,
            "ref_count": len(br),
            "est_count": len(bp),
            "f_measure": round(beat_f1, 4),
        }
    return payload


def _aggregate_clips(clips: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    if not clips:
        return {}
    score_keys = ("root", "majmin", "majmin_inv", "triads", "triads_inv", "sevenths", "sevenths_inv", "mirex")
    present_keys = [k for k in score_keys if all(k in c["scores"] for c in clips)]
    weights = [c["error_breakdown"]["annotated_seconds"] for c in clips]
    total_sec = sum(weights)

    macro_scores = {k: round(sum(c["scores"][k] for c in clips) / len(clips), 4) for k in present_keys}
    weighted_scores = ({k: round(sum(c["scores"][k] * w for c, w in zip(clips, weights)) / total_sec, 4)
                        for k in present_keys} if total_sec > 0 else {})

    err_keys = ("annotated_seconds", "exact_match_seconds", "missed_chord_seconds", "false_fill_seconds",
                "root_error_seconds", "third_flip_seconds", "quality_extension_error_seconds",
                "bass_only_error_seconds")
    err_totals = {k: round(sum(c["error_breakdown"][k] for c in clips), 4) for k in err_keys}
    err_totals["exact_match_ratio"] = (
        round(err_totals["exact_match_seconds"] / err_totals["annotated_seconds"], 4)
        if err_totals["annotated_seconds"] > 0 else 0.0
    )

    b_ref = sum(c["boundary_metrics"]["ref_count"] for c in clips)
    b_est = sum(c["boundary_metrics"]["est_count"] for c in clips)
    b_ok = sum(c["boundary_metrics"]["matched"] for c in clips)
    b_prec = b_ok / b_est if b_est else (1.0 if not b_ref else 0.0)
    b_rec = b_ok / b_ref if b_ref else (1.0 if not b_est else 0.0)
    b_f1 = (2 * b_prec * b_rec / (b_prec + b_rec)) if (b_prec + b_rec) > 0 else 0.0

    inv_ref = sum(c["bass_metrics"]["inversion_ref_seconds"] for c in clips)
    inv_est = sum(c["bass_metrics"]["inversion_est_seconds"] for c in clips)
    inv_ok = sum(c["bass_metrics"]["inversion_correct_seconds"] for c in clips)
    inv_acc = round(inv_ok / inv_ref, 4) if inv_ref > 0 else None
    inv_prec = round(inv_ok / inv_est, 4) if inv_est > 0 else None
    inv_f1 = (round(2 * inv_prec * inv_acc / (inv_prec + inv_acc), 4)
              if (inv_acc is not None and inv_prec is not None and (inv_acc + inv_prec) > 0)
              else (0.0 if (inv_acc is not None and inv_prec is not None) else None))

    pitched_ref = sum(c["bass_metrics"]["pitched_ref_seconds"] for c in clips)
    bass_ok = sum((c["bass_metrics"]["bass_pc_accuracy"] or 0.0) * c["bass_metrics"]["pitched_ref_seconds"]
                  for c in clips)

    agg: Dict[str, Any] = {
        "clip_count": len(clips),
        "macro_scores": macro_scores,
        "duration_weighted_scores": weighted_scores,
        "bass_metrics": {
            "pitched_ref_seconds": round(pitched_ref, 4),
            "bass_pc_accuracy": round(bass_ok / pitched_ref, 4) if pitched_ref > 0 else None,
            "inversion_ref_seconds": round(inv_ref, 4),
            "inversion_est_seconds": round(inv_est, 4),
            "inversion_correct_seconds": round(inv_ok, 4),
            "inversion_accuracy": inv_acc,
            "inversion_precision": inv_prec,
            "inversion_f1": inv_f1,
        },
        "boundary_metrics": {
            "ref_count": b_ref,
            "est_count": b_est,
            "matched": b_ok,
            "precision": round(b_prec, 4),
            "recall": round(b_rec, 4),
            "f1": round(b_f1, 4),
        },
        "error_breakdown": err_totals,
    }
    beat_clips = [c for c in clips if "beat_metrics" in c]
    if beat_clips:
        agg["beat_metrics"] = {
            "clip_count": len(beat_clips),
            "mean_f_measure": round(sum(c["beat_metrics"]["f_measure"] for c in beat_clips) / len(beat_clips), 4),
        }
    return agg


def evaluate_manifest(manifest_path: Path, *, vocab: str = "mirex",
                      boundary_tol: float = 0.25, top_errors: int = 10) -> Dict[str, Any]:
    base = manifest_path.parent
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    entries = manifest.get("clips") or []
    if not entries:
        raise ValueError("Manifest contains no clips")

    def resolve(rel: Optional[str]) -> Optional[Path]:
        if not rel:
            return None
        p = Path(rel)
        return p if p.is_absolute() else (base / p)

    clips = []
    for idx, entry in enumerate(entries):
        clip_id = entry.get("id") or f"clip-{idx + 1}"
        pred_p = resolve(entry["pred"])
        ref_p = resolve(entry["reference"])
        rs, re_, rl = load_chord_annotations(ref_p)
        es, ee, el = load_chord_annotations(pred_p)
        br = load_beats(resolve(entry["beats_ref"])) if entry.get("beats_ref") else None
        bp = load_beats(resolve(entry["beats_pred"])) if entry.get("beats_pred") else None
        res = evaluate_pair(rs, re_, rl, es, ee, el, vocab=vocab, boundary_tol=boundary_tol,
                            top_errors=top_errors, beats_ref=br, beats_pred=bp)
        res["id"] = clip_id
        res["pred"] = str(pred_p)
        res["reference"] = str(ref_p)
        if entry.get("split"):
            res["split"] = entry["split"]
        if entry.get("style"):
            res["style"] = entry["style"]
        clips.append(res)

    by_split = {}
    for split in sorted({c["split"] for c in clips if c.get("split")}):
        by_split[split] = _aggregate_clips([c for c in clips if c.get("split") == split])
    by_style = {}
    for style in sorted({c["style"] for c in clips if c.get("style")}):
        by_style[style] = _aggregate_clips([c for c in clips if c.get("style") == style])

    return {
        "schema": EVAL_SET_SCHEMA,
        "name": manifest.get("name") or manifest_path.stem,
        "manifest": str(manifest_path),
        "vocab": vocab,
        "boundary_tol": boundary_tol,
        "aggregate": _aggregate_clips(clips),
        "by_split": by_split,
        "by_style": by_style,
        "clips": clips,
    }


def render_markdown(report: Dict[str, Any]) -> str:
    if report.get("schema") == EVAL_SET_SCHEMA:
        lines = [f"# Chord Evaluation Set: {report['name']}", ""]
        lines.append("| clip | split | style | root | majmin | mirex | bass_pc | inv_acc | bnd_f1 | exact |")
        lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|")
        for c in report["clips"]:
            sc = c["scores"]
            bm = c["bass_metrics"]
            bd = c["boundary_metrics"]
            eb = c["error_breakdown"]
            inv_s = f"{bm['inversion_accuracy']:.3f}" if bm["inversion_accuracy"] is not None else "-"
            bp_s = f"{bm['bass_pc_accuracy']:.3f}" if bm["bass_pc_accuracy"] is not None else "-"
            lines.append(
                f"| {c['id']} | {c.get('split', '-')} | {c.get('style', '-')} | "
                f"{sc.get('root', 0):.3f} | {sc.get('majmin', 0):.3f} | {sc.get('mirex', 0):.3f} | "
                f"{bp_s} | {inv_s} | {bd['f1']:.3f} | {eb['exact_match_ratio']:.3f} |"
            )
        agg = report["aggregate"]
        dw = agg["duration_weighted_scores"]
        bm = agg["bass_metrics"]
        bd = agg["boundary_metrics"]
        eb = agg["error_breakdown"]
        inv_s = f"{bm['inversion_accuracy']:.3f}" if bm["inversion_accuracy"] is not None else "-"
        bp_s = f"{bm['bass_pc_accuracy']:.3f}" if bm["bass_pc_accuracy"] is not None else "-"
        lines.append(
            f"| **weighted** | - | - | {dw.get('root', 0):.3f} | {dw.get('majmin', 0):.3f} | "
            f"{dw.get('mirex', 0):.3f} | {bp_s} | {inv_s} | {bd['f1']:.3f} | {eb['exact_match_ratio']:.3f} |"
        )
        lines += [
            "", "## Error Breakdown (seconds)", "",
            f"- Annotated: {eb['annotated_seconds']:.2f}s | Exact: {eb['exact_match_seconds']:.2f}s ({eb['exact_match_ratio']:.1%})",
            f"- Missed chord (`ref!=N, est=N`): {eb['missed_chord_seconds']:.2f}s | False fill (`ref=N, est!=N`): {eb['false_fill_seconds']:.2f}s",
            f"- Root error: {eb['root_error_seconds']:.2f}s | Third flip: {eb['third_flip_seconds']:.2f}s | Quality/ext: {eb['quality_extension_error_seconds']:.2f}s | Bass-only: {eb['bass_only_error_seconds']:.2f}s",
        ]
        return "\n".join(lines) + "\n"

    sc = report["scores"]
    bm = report["bass_metrics"]
    bd = report["boundary_metrics"]
    eb = report["error_breakdown"]
    lines = [
        f"# Chord Evaluation: {Path(report['pred']).name} vs {Path(report['reference']).name}", "",
        f"- root={sc.get('root', 0):.4f} · majmin={sc.get('majmin', 0):.4f} (inv={sc.get('majmin_inv', 0):.4f}) · mirex={sc.get('mirex', 0):.4f} · sevenths={sc.get('sevenths', 0):.4f} (inv={sc.get('sevenths_inv', 0):.4f})",
        f"- bass_pc_accuracy={bm['bass_pc_accuracy']} · inversion_accuracy={bm['inversion_accuracy']} (ref={bm['inversion_ref_seconds']:.2f}s) · inversion_precision={bm['inversion_precision']}",
        f"- boundary(±{bd['tolerance_sec']}s): P={bd['precision']:.4f} R={bd['recall']:.4f} F1={bd['f1']:.4f} ({bd['matched']}/{bd['ref_count']})",
        f"- errors ({eb['annotated_seconds']:.2f}s): exact={eb['exact_match_seconds']:.2f}s, missed={eb['missed_chord_seconds']:.2f}s, false_fill={eb['false_fill_seconds']:.2f}s, root={eb['root_error_seconds']:.2f}s, third_flip={eb['third_flip_seconds']:.2f}s, quality={eb['quality_extension_error_seconds']:.2f}s, bass_only={eb['bass_only_error_seconds']:.2f}s",
    ]
    if report.get("top_error_spans"):
        lines += ["", "## Top Error Spans", "", "| start | end | dur | ref | est | category |", "|---:|---:|---:|---|---|---|"]
        for sp in report["top_error_spans"]:
            lines.append(f"| {sp['start']:.2f} | {sp['end']:.2f} | {sp['duration']:.2f} | `{sp['ref']}` | `{sp['est']}` | {sp['category']} |")
    return "\n".join(lines) + "\n"


def _print_single(report: Dict[str, Any]):
    sc = report["scores"]
    bm = report["bass_metrics"]
    bd = report["boundary_metrics"]
    eb = report["error_breakdown"]
    print(f"pred={Path(report['pred']).name} ref={Path(report['reference']).name} vocab={report['vocab']}")
    for k in ("root", "majmin", "majmin_inv", "triads", "triads_inv", "sevenths", "sevenths_inv", "mirex"):
        if k in sc:
            print(f"  {k:12s}: {sc[k]:.4f}")
    print(f"  bass_pc_acc : {bm['bass_pc_accuracy']} (pitched={bm['pitched_ref_seconds']:.2f}s)")
    if bm["inversion_ref_seconds"] > 0 or bm["inversion_est_seconds"] > 0:
        print(f"  inversions  : acc={bm['inversion_accuracy']} prec={bm['inversion_precision']} "
              f"f1={bm['inversion_f1']} (ref={bm['inversion_ref_seconds']:.2f}s, est={bm['inversion_est_seconds']:.2f}s)")
    print(f"  boundary    : P={bd['precision']:.4f} R={bd['recall']:.4f} F1={bd['f1']:.4f} "
          f"(±{bd['tolerance_sec']}s, {bd['matched']}/{bd['ref_count']})")
    print(f"  errors (s)  : exact={eb['exact_match_seconds']:.2f} missed={eb['missed_chord_seconds']:.2f} "
          f"false_fill={eb['false_fill_seconds']:.2f} root={eb['root_error_seconds']:.2f} "
          f"third_flip={eb['third_flip_seconds']:.2f} quality={eb['quality_extension_error_seconds']:.2f} "
          f"bass_only={eb['bass_only_error_seconds']:.2f}")
    if "beat_metrics" in report:
        bt = report["beat_metrics"]
        print(f"  beats       : F1={bt['f_measure']:.4f} ({bt['est_count']}/{bt['ref_count']})")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pred", nargs="?", help="预测和弦文件(.chords.json 或 .lab)")
    ap.add_argument("reference", nargs="?", help="参考标注文件(.lab 或 .chords.json)")
    ap.add_argument("--manifest", type=Path, help="多片段评测清单 JSON (chord-benchmark-v1)")
    ap.add_argument("--vocab", default="mirex", choices=["majmin", "triad", "mirex"])
    ap.add_argument("--boundary-tol", type=float, default=0.25, help="和弦边界匹配容差(秒,默认 0.25)")
    ap.add_argument("--top-errors", type=int, default=10, help="输出的代表性最长错误片段数")
    ap.add_argument("--beats-pred", type=Path, help="单曲评估可选:预测拍点文件(.struct.json 或文本)")
    ap.add_argument("--beats-ref", type=Path, help="单曲评估可选:参考拍点文件")
    ap.add_argument("--out", type=Path, default=None, help="输出 JSON 路径")
    ap.add_argument("--markdown", type=Path, default=None, help="可选输出 Markdown 报告路径")
    args = ap.parse_args()

    if args.manifest:
        if args.pred or args.reference:
            ap.error("Do not combine --manifest with positional pred/reference")
        report = evaluate_manifest(
            args.manifest, vocab=args.vocab, boundary_tol=args.boundary_tol, top_errors=args.top_errors)
        dest = args.out or args.manifest.with_suffix(".eval.json")
        atomic_write_json(dest, report)
        if args.markdown:
            atomic_write_text(args.markdown, render_markdown(report))
        agg = report["aggregate"]
        print(f"manifest={args.manifest.name} clips={agg['clip_count']} vocab={args.vocab}")
        print("  weighted:", agg["duration_weighted_scores"])
        print("  bass    :", agg["bass_metrics"])
        print("  boundary:", agg["boundary_metrics"])
        print("  errors  :", agg["error_breakdown"])
        print(f"-> {dest}")
        return

    if not args.pred or not args.reference:
        ap.error("Supply pred and reference, or --manifest")

    pred_path = Path(args.pred)
    ref_path = Path(args.reference)
    es, ee, el = load_chord_annotations(pred_path)
    rs, re_, rl = load_chord_annotations(ref_path)
    br = load_beats(args.beats_ref) if args.beats_ref else None
    bp = load_beats(args.beats_pred) if args.beats_pred else None
    report = evaluate_pair(
        rs, re_, rl, es, ee, el, vocab=args.vocab, boundary_tol=args.boundary_tol,
        top_errors=args.top_errors, beats_ref=br, beats_pred=bp)
    report["pred"] = str(pred_path)
    report["reference"] = str(ref_path)
    _print_single(report)

    dest = args.out or pred_path.with_suffix(".eval.json")
    atomic_write_json(dest, report)
    if args.markdown:
        atomic_write_text(args.markdown, render_markdown(report))
    print(f"-> {dest}")


if __name__ == "__main__":
    main()
