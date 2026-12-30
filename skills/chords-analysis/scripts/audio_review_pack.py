#!/usr/bin/env python3
"""Slice high-risk disputed passages into short mix/stem WAVs paired with cross_verify evidence."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).parent))

import cross_verify as CV
import harmony as H
from pipeline_io import atomic_write_json, atomic_write_text, file_sha256
from score_evidence import voice_check
from separation import read_separation, source_id

PACK_SCHEMA = "audio-review-pack-v1"
CHORDS_SUFFIX = ".chords.json"


def _read_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _is_readable_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _resolve_audio(doc: Dict[str, Any], chords_path: Path, override: Optional[Path]) -> Optional[Path]:
    if override is not None:
        return override.resolve()
    song = doc.get("song") or {}
    if song.get("source_file"):
        try:
            cand = Path(song["source_file"]).resolve()
            if _is_readable_file(cand):
                return cand
        except OSError:
            pass
    stem = chords_path.name.removesuffix(CHORDS_SUFFIX)
    for rel in (f"audio/{stem}.recording.mp3", f"audio/{stem}.m4a"):
        cand = chords_path.parent / rel
        if _is_readable_file(cand):
            return cand
    return None


def _discover_stems(chords_path: Path, digest: Optional[str]) -> Dict[str, Path]:
    """Find aligned separated stem WAVs whose separation manifest matches source_sha256."""
    stem_name = chords_path.name.removesuffix(CHORDS_SUFFIX)
    root = chords_path.parent
    found: Dict[str, Path] = {}
    trans_path = root / f"{stem_name}.transcription.json"
    if trans_path.is_file():
        trans = _read_json(trans_path)
        if not digest or trans.get("source_sha256") in (None, digest):
            for _, rel in (trans.get("separations") or {}).items():
                sep = read_separation(root / rel)
                if not sep:
                    continue
                meta, stem_map = sep
                if digest and meta.get("source_sha256") not in (None, digest):
                    continue
                for k, p in stem_map.items():
                    if k in ("vocals", "bass", "piano", "guitar") and _is_readable_file(p):
                        found[k] = p
    voices_path = root / f"{stem_name}.voices.json"
    if voices_path.is_file():
        voices = _read_json(voices_path)
        sep_rel = voices.get("separation")
        if sep_rel and (not digest or voices.get("source_sha256") in (None, digest)):
            sep = read_separation(root / sep_rel)
            if sep:
                meta, stem_map = sep
                if not digest or meta.get("source_sha256") in (None, digest):
                    for k, p in stem_map.items():
                        if k in ("vocals", "bass") and k not in found and _is_readable_file(p):
                            found[k] = p
    return found


def _slice_wav(src: Path, dst: Path, start: float, duration: float):
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp.wav")
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.4f}", "-i", str(src),
             "-t", f"{duration:.4f}", "-acodec", "pcm_s16le", str(tmp)],
            check=True,
        )
        tmp.replace(dst)
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise


def _probe_pitches_for_packet(packet: Dict[str, Any], vocal_rows: List[Dict[str, Any]]) -> List[int]:
    pitches: List[int] = []
    for comp in packet.get("comparisons") or []:
        for names in (comp.get("candidate_tones_beyond_common") or {}).values():
            for name in names:
                try:
                    pc = H.pc_index(name)
                except ValueError:
                    continue
                for octave in (3, 4):
                    midi = 12 * (octave + 1) + pc
                    if midi not in pitches:
                        pitches.append(midi)
    for row in vocal_rows:
        m = int(row["midi"])
        for cand in (m - 1, m, m + 1):
            if 0 <= cand <= 127 and cand not in pitches:
                pitches.append(cand)
        for wm in row.get("written_midi") or []:
            if 0 <= int(wm) <= 127 and int(wm) not in pitches:
                pitches.append(int(wm))
    return pitches[:12]


def discover_disputes(chords_path: Path, *, max_spans: int = 10,
                      max_span_sec: float = 8.0) -> List[Dict[str, Any]]:
    """Collect and rank high-risk windows (no-chord dropouts, vocal residuals, conflicts, key breaks)."""
    doc = _read_json(chords_path)
    song = doc.get("song") or {}
    digest = song.get("source_sha256")
    duration = float(song.get("duration_sec") or max((c["end"] for c in (doc.get("chords") or [])), default=0.0))
    stem = chords_path.name.removesuffix(CHORDS_SUFFIX)
    root = chords_path.parent

    trans = None
    trans_path = root / f"{stem}.transcription.json"
    if trans_path.is_file():
        cand = _read_json(trans_path)
        if not digest or cand.get("source_sha256") in (None, digest):
            trans = cand
    trans_notes = [n for n in ((trans or {}).get("notes") or []) if n.get("stem") != "drums"]

    local = None
    local_path = root / f"{stem}.localkeys.json"
    if local_path.is_file():
        cand = _read_json(local_path)
        if not digest or cand.get("source_sha256") in (None, digest):
            local = cand

    candidates: List[Dict[str, Any]] = []

    # 1. Suspicious N spans with overlapping/starting pitched notes or engine conflict
    for c in doc.get("chords") or []:
        if c["label"] != "N":
            continue
        s, e = float(c["start"]), float(c["end"])
        dur = e - s
        if dur < 0.4:
            continue
        ov = [n for n in trans_notes if n["start"] < e and n["end"] > s]
        starting = [n for n in ov if s <= n["start"] < e]
        if len(starting) >= 1 or len(ov) >= 2 or c.get("confidence") == "conflict":
            clipped_e = min(e, s + max_span_sec)
            candidates.append({
                "start": round(s, 3),
                "end": round(clipped_e, 3),
                "kind": "no_chord_with_notes",
                "priority": round(100.0 + min(dur, 10.0) + min(len(starting), 10) * 1.5, 2),
                "summary": f"N span ({dur:.2f}s) with {len(ov)} overlapping / {len(starting)} starting pitched notes",
                "stems_hint": ["bass", "piano", "guitar"],
            })

    # 2. Vocal residual pitch discrepancies (if vocal stem is available)
    if trans is not None:
        try:
            vc = voice_check(chords_path, trans)
            if vc.get("status") == "measured":
                for row in vc.get("rows") or []:
                    s, e = float(row["start"]), float(row["end"])
                    dur = e - s
                    candidates.append({
                        "start": round(s, 3),
                        "end": round(e, 3),
                        "kind": "vocal_residual",
                        "priority": round(95.0 + dur * 10.0 + (5.0 if row.get("written_midi") else 0.0), 2),
                        "summary": f"Vocal periodicity MIDI {row['midi']} conflicts with written {row.get('written_midi')}",
                        "stems_hint": ["vocals"],
                        "vocal_rows": [row],
                    })
        except Exception:
            pass

    # 3. High-conflict chord regions (merge adjacent conflicts within 0.8s, capped at max_span_sec)
    conflict_spans: List[Dict[str, Any]] = []
    ens_intervals = ((doc.get("ensemble") or {}).get("intervals") or [])
    for c in doc.get("chords") or []:
        if c.get("confidence") != "conflict" or c["label"] == "N":
            continue
        s, e = float(c["start"]), float(c["end"])
        c_share = float(c.get("conflict_share") or 1.0)
        c_sec = (e - s) * c_share
        if c_sec < 0.35:
            continue
        root_disagree = any(
            (not it.get("root_agree", True)) and it["start"] < e and it["end"] > s
            for it in ens_intervals
        )
        if (conflict_spans and s - conflict_spans[-1]["end"] <= 0.8
                and e - conflict_spans[-1]["start"] <= max_span_sec):
            prev = conflict_spans[-1]
            prev["end"] = e
            prev["conflict_sec"] += c_sec
            prev["root_disagree"] = prev["root_disagree"] or root_disagree
            prev["labels"].append(c["label"])
        else:
            conflict_spans.append({
                "start": s,
                "end": min(e, s + max_span_sec),
                "conflict_sec": c_sec,
                "root_disagree": root_disagree,
                "labels": [c["label"]],
            })

    for sp in conflict_spans:
        base = 80.0 if sp["root_disagree"] else 62.0
        uniq = list(dict.fromkeys(sp["labels"]))
        candidates.append({
            "start": round(sp["start"], 3),
            "end": round(sp["end"], 3),
            "kind": "engine_conflict",
            "priority": round(base + min(sp["conflict_sec"], 6.0) * 3.0, 2),
            "summary": f"Engine {'root ' if sp['root_disagree'] else 'quality '}conflict ({sp['conflict_sec']:.2f}s): {' -> '.join(uniq[:4])}",
            "stems_hint": ["bass", "piano", "guitar"],
        })

    # 4. Local-key departure coverage gaps
    for br in (local or {}).get("breaks") or []:
        if br.get("relation") != "departure":
            continue
        ws = float(br.get("worst_start", br["start"]))
        end = min(float(br["end"]), ws + min(6.0, max_span_sec), duration or float(br["end"]))
        if end <= ws:
            continue
        gain = float(br.get("gain") or 0.0)
        candidates.append({
            "start": round(ws, 3),
            "end": round(end, 3),
            "kind": "key_break",
            "priority": round(72.0 + gain * 20.0, 2),
            "summary": f"Local key break: {br.get('section_key')} -> {br.get('alt_key')} (cov {br.get('worst_coverage')})",
            "stems_hint": ["bass", "piano"],
        })

    # Priority-first deduplication with per-kind diversity guarantee so one category
    # cannot crowd out other dispute types (e.g. engine conflicts or key breaks).
    candidates.sort(key=lambda item: (-item["priority"], item["start"]))
    selected: List[Dict[str, Any]] = []

    def overlaps_any(cand: Dict[str, Any]) -> bool:
        s, e = cand["start"], cand["end"]
        dur = max(1e-6, e - s)
        for kept in selected:
            ov = min(e, kept["end"]) - max(s, kept["start"])
            if ov > 0 and ov / min(dur, max(1e-6, kept["end"] - kept["start"])) >= 0.45:
                return True
        return False

    # Pass 1: pick top non-overlapping representative from each present dispute category.
    seen_kinds = set()
    for cand in candidates:
        if len(selected) >= max_spans:
            break
        if cand["kind"] not in seen_kinds and not overlaps_any(cand):
            selected.append(cand)
            seen_kinds.add(cand["kind"])

    # Pass 2: fill remaining budget strictly by priority.
    for cand in candidates:
        if len(selected) >= max_spans:
            break
        if cand not in selected and not overlaps_any(cand):
            selected.append(cand)

    selected.sort(key=lambda item: item["start"])
    return selected


def build_review_pack(chords_path: Path, outdir: Path, *,
                      audio: Optional[Path] = None, max_spans: int = 10,
                      pad: float = 1.5, align_repeats: bool = False,
                      slice_audio: bool = True) -> Dict[str, Any]:
    chords_path = chords_path.resolve()
    outdir = outdir.resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    doc = _read_json(chords_path)
    song = doc.get("song") or {}
    digest = song.get("source_sha256")
    duration = float(song.get("duration_sec") or max((c["end"] for c in (doc.get("chords") or [])), default=0.0))

    resolved_audio = _resolve_audio(doc, chords_path, audio)
    audio_verified = bool(resolved_audio and digest and file_sha256(resolved_audio) == digest)
    stems_map = _discover_stems(chords_path, digest)
    disputes = discover_disputes(chords_path, max_spans=max_spans)

    items = []
    for idx, d in enumerate(disputes, start=1):
        span_id = f"span_{idx:02d}"
        s = max(0.0, float(d["start"]))
        e = min(duration, float(d["end"])) if duration > 0 else float(d["end"])
        if e <= s:
            continue
        packet = CV.inspect(chords_path, s, e)
        vocal_rows = d.get("vocal_rows") or []

        probe_res = None
        if resolved_audio and audio_verified:
            target_pitches = _probe_pitches_for_packet(packet, vocal_rows)
            if target_pitches:
                try:
                    probe_res = CV.probe(resolved_audio, digest, s, e, target_pitches)
                except Exception:
                    probe_res = None

        repeat_res = None
        if align_repeats and resolved_audio and audio_verified:
            try:
                repeat_res = CV.compare_occurrences(chords_path, packet, resolved_audio)
            except Exception:
                repeat_res = None

        clip_start = round(max(0.0, s - pad), 3)
        clip_end = round(min(duration, e + pad) if duration > 0 else (e + pad), 3)
        clip_dur = round(max(0.1, clip_end - clip_start), 3)
        clips: Dict[str, str] = {}
        if slice_audio and resolved_audio and resolved_audio.is_file():
            mix_dst = outdir / "clips" / f"{span_id}_mix.wav"
            _slice_wav(resolved_audio, mix_dst, clip_start, clip_dur)
            clips["mix"] = mix_dst.relative_to(outdir).as_posix()
            for st_name in d.get("stems_hint") or []:
                if st_name in stems_map:
                    st_dst = outdir / "clips" / f"{span_id}_{st_name}.wav"
                    _slice_wav(stems_map[st_name], st_dst, clip_start, clip_dur)
                    clips[st_name] = st_dst.relative_to(outdir).as_posix()

        items.append({
            "id": span_id,
            "kind": d["kind"],
            "priority": d["priority"],
            "summary": d["summary"],
            "recording_seconds": [s, e],
            "clip_window_seconds": [clip_start, clip_end],
            "target_offset_in_clip_seconds": [round(s - clip_start, 3), round(e - clip_start, 3)],
            "clips": clips,
            "chord_estimates": packet.get("chord_estimates") or [],
            "engine_votes": (packet.get("engine_votes") or {}).get("rows") or [],
            "comparisons": packet.get("comparisons") or [],
            "no_chord_claims": packet.get("no_chord_claims") or [],
            "symbolic_chord_candidates": (packet.get("score_evidence") or {}).get("symbolic_chord_candidates") or [],
            "melody_step_motion": (packet.get("score_evidence") or {}).get("melody_step_motion") or [],
            "vocal_residual": vocal_rows,
            "original_mix_probe": probe_res,
            "repeat_alignment": repeat_res,
        })

    pack = {
        "schema": PACK_SCHEMA,
        "chords_file": str(chords_path),
        "source_sha256": digest,
        "audio_file": str(resolved_audio) if resolved_audio else None,
        "audio_fingerprint_verified": audio_verified,
        "available_stems": sorted(stems_map),
        "span_count": len(items),
        "spans": items,
    }
    atomic_write_json(outdir / "review-pack.json", pack)
    atomic_write_text(outdir / "review-pack.md", render_pack_markdown(pack))
    return pack


def render_pack_markdown(pack: Dict[str, Any]) -> str:
    lines = [
        f"# Multimodal Audio Review Pack ({pack['span_count']} spans)",
        "",
        f"- chords: `{Path(pack['chords_file']).name}`",
        f"- audio: `{Path(pack['audio_file']).name if pack['audio_file'] else 'none'}` (fingerprint_verified={pack['audio_fingerprint_verified']})",
        f"- stems: {', '.join(pack['available_stems']) or 'none'}",
        "",
    ]
    for sp in pack["spans"]:
        s, e = sp["recording_seconds"]
        off_s, off_e = sp["target_offset_in_clip_seconds"]
        lines.append(f"## {sp['id']} · `{s:.2f}–{e:.2f}s` · {sp['kind']} (priority {sp['priority']})")
        lines.append(f"- **Flag**: {sp['summary']}")
        lines.append(f"- **Target inside clip**: `{off_s:.2f}–{off_e:.2f}s` (clip covers `{sp['clip_window_seconds'][0]:.2f}–{sp['clip_window_seconds'][1]:.2f}s`)")
        if sp["clips"]:
            clip_list = ", ".join(f"{k}=`{v}`" for k, v in sp["clips"].items())
            lines.append(f"- **Audio slices**: {clip_list}")
        chords_txt = ", ".join(f"`{c['label']}` ({c['start']:.2f}-{c['end']:.2f}s)" for c in sp["chord_estimates"][:5])
        if chords_txt:
            lines.append(f"- **Baseline chords**: {chords_txt}")
        if sp["symbolic_chord_candidates"]:
            sym_txt = ", ".join(f"`{c['label']}` (fit {c['fit']})" for c in sp["symbolic_chord_candidates"])
            lines.append(f"- **Symbolic note candidates**: {sym_txt}")
        if sp["original_mix_probe"]:
            pr = sp["original_mix_probe"]
            lines.append(f"- **Mix probe**: rms={pr.get('rms_dbfs')} dBFS, pitches={pr.get('target_frequency_dbfs_by_midi')}")
        if sp["vocal_residual"]:
            lines.append(f"- **Vocal residual**: {sp['vocal_residual']}")
        lines.append("")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("chords", type=Path, help="现有分析的 <name>.chords.json")
    ap.add_argument("--outdir", type=Path, required=True, help="输出复核包目录")
    ap.add_argument("--audio", type=Path, help="原录音或试听音频路径(用于切短片与频点探测)")
    ap.add_argument("--max-spans", type=int, default=10, help="最多导出多少个高优先级争议窗(默认 10)")
    ap.add_argument("--pad", type=float, default=1.5, help="每个短片前后附带的上下文秒数(默认 1.5)")
    ap.add_argument("--align-repeats", action="store_true", help="对可验证原音同时附带 DTW 跨遍对齐")
    ap.add_argument("--no-clips", action="store_true", help="只生成 JSON/MD 证据清单,不切片 WAV")
    args = ap.parse_args()

    pack = build_review_pack(
        args.chords, args.outdir, audio=args.audio, max_spans=args.max_spans,
        pad=args.pad, align_repeats=args.align_repeats, slice_audio=not args.no_clips,
    )
    print(f"review-pack: {pack['span_count']} spans -> {args.outdir / 'review-pack.json'}")


if __name__ == "__main__":
    main()
