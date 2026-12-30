#!/usr/bin/env python3
"""Publish note-level and beat-grid/meter revisions back into an existing analysis with backup & rollback."""

import argparse
from bisect import bisect_right
from collections import Counter
from copy import deepcopy
from importlib import import_module
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from typing import Any, Dict, List, Optional, Tuple
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).parent))

import harmony as H
from pipeline_io import atomic_write_json, atomic_write_text, file_sha256, verify_track_artifacts
from review_publish import read, run
from separation import source_id

CHORDS_SUFFIX = ".chords.json"
NOTE_EDIT_SCHEMA = "note-edits-v1"
METER_EDIT_SCHEMA = "meter-edits-v1"
NOTE_HISTORY_DIR = ".note-history"
METER_HISTORY_DIR = ".meter-history"


def _midi_name(midi: int) -> str:
    return f"{H.PC_SHARP[midi % 12]}{midi // 12 - 1}"


def _resolve_audio(doc: Dict[str, Any], override: Optional[Path]) -> Optional[Path]:
    if override is not None:
        return override.resolve()
    raw = (doc.get("song") or {}).get("source_file")
    if raw:
        try:
            cand = Path(raw).resolve()
            if cand.is_file():
                return cand
        except OSError:
            pass
    return None


def _recompute_chords_bar_beat_and_meter(chords_doc: Dict[str, Any], struct_doc: Dict[str, Any]) -> Dict[str, Any]:
    """Re-project bar/beat/meter on chords (preserving manual chord labels if timeline_edit exists)."""
    result = deepcopy(chords_doc)
    beats = sorted(float(b) for b in (struct_doc.get("beats") or []))
    downbeats = sorted(float(d) for d in (struct_doc.get("downbeats") or []))
    meter_map = sorted(struct_doc.get("meter_map") or [], key=lambda m: int(m["bar"]))
    default_num = int(struct_doc.get("meter") or (meter_map[0]["numerator"] if meter_map else 4))
    default_den = int(meter_map[0]["denominator"]) if meter_map else 4

    def meter_for_bar(bar_num: Optional[int]) -> List[int]:
        if not bar_num or not meter_map:
            return [default_num, default_den]
        active = meter_map[0]
        for change in meter_map:
            if int(change["bar"]) <= bar_num:
                active = change
            else:
                break
        return [int(active["numerator"]), int(active["denominator"])]

    for c in result.get("chords") or []:
        t = float(c["start"])
        bar = bisect_right(downbeats, t + 1e-6) if downbeats else 0
        if bar > 0:
            bar_start = downbeats[bar - 1]
            beat = (1 + bisect_right(beats, t + 1e-6) - bisect_right(beats, bar_start + 1e-6)) if beats else 1
            c["bar"] = bar
            c["beat"] = max(1, beat)
            c["meter"] = meter_for_bar(bar)
        else:
            c["bar"] = None
            c["beat"] = None
            c["meter"] = [default_num, default_den]

    struct_summary = dict(result.get("structure") or {})
    struct_summary.update({
        "engine": struct_doc.get("engine", struct_summary.get("engine")),
        "bpm": struct_doc.get("bpm"),
        "meter": struct_doc.get("meter", default_num),
        "meter_map": meter_map,
        "tempo_range": struct_doc.get("tempo_range"),
        "tempo_curve": struct_doc.get("tempo_curve"),
        "downbeats": len(downbeats),
        "segments": struct_doc.get("segments", struct_summary.get("segments") or []),
    })
    result["structure"] = struct_summary
    if struct_doc.get("bpm") is not None:
        result["song"]["tempo_bpm"] = struct_doc["bpm"]
    result["song"]["meter"] = struct_doc.get("meter", default_num)
    return result


def _recompute_chords_bass_inversions(chords_doc: Dict[str, Any], bass_notes: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Recompute bass_pc, bass_share, and slash-bass inversions from updated bass notes."""
    result = deepcopy(chords_doc)
    global_key = (result.get("song") or {}).get("key")
    global_flats = H.is_flat_key(global_key) if global_key else False
    inversions = 0
    hist = Counter()
    for c in result.get("chords") or []:
        label = c["label"]
        if label == "N":
            c["bass_pc"] = None
            c["bass_share"] = None
            hist[label] += c["end"] - c["start"]
            continue
        k = c.get("key_context") or global_key
        use_flats = H.is_flat_key(k) if k else global_flats
        bpc, bdur, btot = H.dominant_bass_pc(bass_notes, c["start"], c["end"])
        bshare = round(bdur / btot, 3) if (bpc is not None and btot > 0) else None
        c["bass_pc"] = bpc
        c["bass_share"] = bshare
        body, existing_slash = H.split_slash(label)
        # Preserve explicit manual slash bass if chord was manually locked; otherwise derive from bass stem.
        if c.get("confidence") == "manual" and existing_slash:
            new_label = label
        else:
            pcs = {H.pc_index(p) for p in H.label_pitch_classes(body, use_flats)}
            slash = bpc if (bpc is not None and bpc in pcs and (bshare or 0.0) >= 0.5) else None
            new_label = H.respell_label(body, use_flats, slash)
        c["label"] = new_label
        if "/" in new_label:
            inversions += 1
        hist[new_label] += c["end"] - c["start"]

    counts = {lab: round(sec, 1) for lab, sec in hist.most_common()}
    result["stats"] = dict(result.get("stats") or {}, total_chords=len(result["chords"]),
                           chord_histogram=counts, unique_labels=list(counts))
    if result.get("voices"):
        result["voices"]["bass_notes"] = len(bass_notes)
        result["voices"]["bass_inversions"] = inversions
    return result


def apply_note_patch(trans_doc: Dict[str, Any], voices_doc: Optional[Dict[str, Any]],
                     patch: Dict[str, Any], revision: str, parent_sha256: str) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]], set]:
    """Apply note-edits-v1 operations (add/replace/delete) to transcription and matching voices."""
    if patch.get("schema") != NOTE_EDIT_SCHEMA:
        raise ValueError(f"Expected schema {NOTE_EDIT_SCHEMA!r}")
    expected_sha = trans_doc.get("source_sha256")
    if expected_sha and patch.get("source_sha256") and patch["source_sha256"] != expected_sha:
        raise ValueError("Note edit patch belongs to a different recording (source_sha256 mismatch)")
    ops = patch.get("edits")
    if not isinstance(ops, list) or not ops:
        raise ValueError("Note patch must contain a non-empty 'edits' list")

    updated_trans = deepcopy(trans_doc)
    notes = [dict(n) for n in (updated_trans.get("notes") or [])]
    touched_stems = set()
    applied_count = 0

    for idx, edit in enumerate(ops):
        op = edit.get("op")
        stem = str(edit.get("stem") or "mix")
        tol = float(edit.get("tol", 0.06))
        if op == "add":
            start, end, midi = float(edit["start"]), float(edit["end"]), int(edit["midi"])
            if not (0 <= midi <= 127) or end <= start:
                raise ValueError(f"Invalid add edit #{idx}: midi={midi}, start={start}, end={end}")
            entry = {"start": round(start, 4), "end": round(end, 4), "midi": midi,
                     "stem": stem, "amp": float(edit.get("amp", 0.6)), "edited": True}
            notes.append(entry)
            touched_stems.add(stem)
            applied_count += 1
        elif op in ("replace", "delete"):
            target_t = float(edit["start"])
            old_midi = int(edit["old_midi"]) if edit.get("old_midi") is not None else None
            match_idx = None
            best_dt = tol + 1.0
            for j, n in enumerate(notes):
                if str(n.get("stem", "mix")) != stem:
                    continue
                if old_midi is not None and int(n["midi"]) != old_midi:
                    continue
                dt = abs(float(n["start"]) - target_t)
                if dt <= tol and dt < best_dt:
                    best_dt = dt
                    match_idx = j
            if match_idx is None:
                raise ValueError(f"Edit #{idx} ({op}) matched no note on stem={stem!r} near {target_t}s (old_midi={old_midi})")
            if op == "delete":
                notes.pop(match_idx)
            else:
                target = notes[match_idx]
                if "midi" in edit:
                    midi = int(edit["midi"])
                    if not (0 <= midi <= 127):
                        raise ValueError(f"Invalid midi {midi} in edit #{idx}")
                    target["midi"] = midi
                if "new_start" in edit:
                    target["start"] = round(float(edit["new_start"]), 4)
                if "end" in edit:
                    target["end"] = round(float(edit["end"]), 4)
                if float(target["end"]) <= float(target["start"]):
                    raise ValueError(f"Invalid note bounds after edit #{idx}")
                target["edited"] = True
            touched_stems.add(stem)
            applied_count += 1
        else:
            raise ValueError(f"Unsupported note edit op: {op!r}")

    notes.sort(key=lambda n: (float(n["start"]), str(n.get("stem", "")), int(n["midi"])))
    updated_trans["notes"] = notes
    stems_meta = dict(updated_trans.get("stems") or {})
    counts = Counter(str(n.get("stem", "mix")) for n in notes)
    for stem_name in set(stems_meta) | touched_stems:
        entry = dict(stems_meta.get(stem_name) or {"model": "manual-edit", "note_source": "manual"})
        entry["notes"] = counts.get(stem_name, 0)
        stems_meta[stem_name] = entry
    updated_trans["stems"] = stems_meta
    updated_trans["note_edit"] = {
        "revision": revision,
        "parent_sha256": parent_sha256,
        "source_sha256": expected_sha,
        "applied_ops": applied_count,
        "touched_stems": sorted(touched_stems),
    }

    updated_voices = None
    if voices_doc is not None and touched_stems.intersection({"bass", "vocals", "melody"}):
        updated_voices = deepcopy(voices_doc)
        if "bass" in touched_stems:
            bass_rows = [
                {"start": float(n["start"]), "end": float(n["end"]), "midi": int(n["midi"]),
                 "name": _midi_name(int(n["midi"])), "amp": float(n.get("amp", 0.6))}
                for n in notes if str(n.get("stem", "")) == "bass"
            ]
            updated_voices.setdefault("bass", {})["notes"] = bass_rows
            updated_voices["bass"]["edited"] = True
        if touched_stems.intersection({"vocals", "melody"}):
            vox_rows = [
                {"start": float(n["start"]), "end": float(n["end"]), "midi": int(n["midi"]),
                 "name": _midi_name(int(n["midi"]))}
                for n in notes if str(n.get("stem", "")) in ("vocals", "melody")
            ]
            updated_voices.setdefault("melody", {})["notes"] = vox_rows
            updated_voices["melody"]["edited"] = True
        updated_voices["note_edit"] = updated_trans["note_edit"]

    return updated_trans, updated_voices, touched_stems


def apply_meter_patch(struct_doc: Dict[str, Any], patch: Dict[str, Any],
                      revision: str, parent_sha256: str) -> Dict[str, Any]:
    """Apply downbeat, beat, and/or meter_map revisions onto a struct.json document."""
    schema = patch.get("schema")
    if schema not in (None, METER_EDIT_SCHEMA):
        raise ValueError(f"Expected schema {METER_EDIT_SCHEMA!r} or plain meter-map JSON")
    expected_sha = struct_doc.get("source_sha256")
    if expected_sha and patch.get("source_sha256") and patch["source_sha256"] != expected_sha:
        raise ValueError("Meter edit belongs to a different recording (source_sha256 mismatch)")

    updated = deepcopy(struct_doc)
    downbeats = patch.get("downbeats")
    beats = patch.get("beats")
    changes = patch.get("changes") or patch.get("meter_map")
    if downbeats is None and beats is None and changes is None:
        raise ValueError("Meter patch must supply at least one of 'downbeats', 'beats', or 'changes'")

    if downbeats is not None:
        downbeats = [round(float(x), 4) for x in downbeats]
        if len(downbeats) < 2 or any(b <= a for a, b in zip(downbeats, downbeats[1:])):
            raise ValueError("downbeats must contain at least 2 strictly increasing timestamps")
        updated["downbeats"] = downbeats
    else:
        downbeats = [float(x) for x in (updated.get("downbeats") or [])]

    if changes is not None:
        meter_map = []
        last_bar = 0
        for row in changes:
            bar = int(row["bar"])
            num = int(row["numerator"])
            den = int(row.get("denominator", 4))
            if bar <= last_bar or num <= 0 or den not in (1, 2, 4, 8, 16):
                raise ValueError(f"Invalid meter change entry: {row!r}")
            t = downbeats[bar - 1] if 1 <= bar <= len(downbeats) else float(row.get("time", 0.0))
            meter_map.append({"bar": bar, "time": round(float(t), 4),
                              "numerator": num, "denominator": den, "source": "manual"})
            last_bar = bar
        if not meter_map or meter_map[0]["bar"] != 1:
            raise ValueError("meter changes must start at bar 1")
        updated["meter_map"] = meter_map
        updated["meter"] = meter_map[0]["numerator"]
    else:
        meter_map = updated.get("meter_map") or []
        for row in meter_map:
            b = int(row["bar"])
            if 1 <= b <= len(downbeats):
                row["time"] = round(float(downbeats[b - 1]), 4)

    def num_for_bar(bar_idx: int) -> int:
        if not meter_map:
            return int(updated.get("meter") or 4)
        active = int(meter_map[0]["numerator"])
        for row in meter_map:
            if int(row["bar"]) <= bar_idx:
                active = int(row["numerator"])
            else:
                break
        return active

    if beats is not None:
        beats = [round(float(x), 4) for x in beats]
        if len(beats) < 2 or any(b <= a for a, b in zip(beats, beats[1:])):
            raise ValueError("beats must contain at least 2 strictly increasing timestamps")
        updated["beats"] = beats
    elif patch.get("downbeats") is not None or changes is not None:
        # Rebuild beats cleanly from downbeats and local meter numerators
        rebuilt_beats = []
        for i in range(len(downbeats) - 1):
            a, b = downbeats[i], downbeats[i + 1]
            n = max(1, num_for_bar(i + 1))
            for k in range(n):
                rebuilt_beats.append(round(a + (b - a) * (k / n), 4))
        if downbeats:
            rebuilt_beats.append(round(downbeats[-1], 4))
        updated["beats"] = rebuilt_beats
        beats = rebuilt_beats
    else:
        beats = [float(x) for x in (updated.get("beats") or [])]

    # Recompute BPM & tempo curve from updated beats
    diffs = [b - a for a, b in zip(beats, beats[1:]) if b > a]
    if diffs:
        sorted_d = sorted(diffs)
        med = sorted_d[len(sorted_d) // 2]
        updated["bpm"] = round(60.0 / med, 1)
        bpms = [round(60.0 / d, 1) for d in diffs]
        updated["tempo_range"] = [min(bpms), max(bpms)]
        updated["tempo_curve"] = [{"time": round(beats[i], 3), "bpm": bpms[i]} for i in range(len(bpms))]

    updated["meter_edit"] = {
        "revision": revision,
        "parent_sha256": parent_sha256,
        "source_sha256": expected_sha,
    }
    return updated


def _rebuild_downstream(stage: Path, original: Path, stem: str, chords_doc: Dict[str, Any],
                        audio: Optional[Path], *, lang: str, render: bool,
                        rebuild_transcription_score: bool):
    chords_name = Path(f"{stem}{CHORDS_SUFFIX}")
    atomic_write_json(stage / chords_name, chords_doc)
    atomic_write_text(stage / f"{stem}.lab", "\n".join(
        f"{c['start']:.3f}\t{c['end']:.3f}\t{H.to_harte(c['label'])}"
        for c in (chords_doc.get("chords") or [])) + "\n")

    common = ("--outdir", ".", "--lang", lang)
    run(stage, "06_local_keys.py", chords_name, "--json-only", *common)
    map_cmd = ["04_map.py", chords_name, "--combined", "--local-keys", f"{stem}.localkeys.json", *common]
    if (original / f"{stem}.materials.json").is_file():
        run(stage, "07_sections.py", chords_name, "--json-only", *common)
        map_cmd += ["--materials", f"{stem}.materials.json"]
    run(stage, *map_cmd)

    if not render:
        return

    trans_file = stage / f"{stem}.transcription.json"
    struct_file = stage / f"{stem}.struct.json"
    if rebuild_transcription_score and trans_file.is_file() and (original / f"{stem}.transcribed.musicxml").is_file():
        t_cmd = ["transcription_score.py", trans_file.name, "--outdir", ".", "--lang", lang, "--no-pdf"]
        if struct_file.is_file():
            t_cmd += ["--struct", struct_file.name]
        if audio is not None:
            t_cmd += ["--audio", str(audio)]
        run(stage, *t_cmd)

    if audio is not None and (original / f"{stem}.score.musicxml").is_file():
        score_cmd = ["08_score.py", chords_name, "--outdir", ".", "--audio", str(audio), "--no-pdf", *common]
        if not (stage / f"{stem}.voices.json").is_file():
            score_cmd.append("--no-voices")
        if trans_file.is_file():
            score_cmd += ["--transcription", trans_file.name]
        else:
            score_cmd.append("--no-transcription")
        run(stage, *score_cmd)

    if audio is not None and (original / f"{stem}.player.html").is_file():
        player_cmd = ["11_player.py", chords_name, "--outdir", ".", "--audio", str(audio), "--include-review", *common]
        if not (stage / f"{stem}.voices.json").is_file():
            player_cmd.append("--no-voices")
        run(stage, *player_cmd)


def _atomic_swap_with_history(root: Path, stage: Path, stem: str, history_subdir: str,
                              revision: str, patch_payload: Dict[str, Any],
                              written_names: List[Path], *, lang: str) -> Path:
    history = root / history_subdir / stem / revision
    index = Path("index.html")
    bundled = (root / index).is_file() and "10_bundle.py" in (root / index).read_text(encoding="utf-8")
    targets = list(written_names)
    if bundled and index not in targets:
        targets.append(index)

    lock = root / ".analysis-edit-lock"
    lock.mkdir()
    replaced = []
    try:
        history.mkdir(parents=True)
        atomic_write_json(history / "edit.json", patch_payload)
        for rel in targets:
            prior = root / rel
            if prior.is_file():
                backup = history / rel
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(prior, backup)
        try:
            for rel in targets:
                prior = root / rel
                if rel == index:
                    bundler = import_module("10_bundle")
                    tracks = bundler.collect(root, lang=lang)
                    page = bundler.render(tracks, None, root, lang=lang)
                    atomic_write_text(stage / index, page)
                prior.parent.mkdir(parents=True, exist_ok=True)
                os.replace(stage / rel, prior)
                replaced.append(rel)
        except Exception:
            for rel in reversed(replaced):
                backup = history / rel
                prior = root / rel
                if backup.is_file():
                    shutil.copy2(backup, prior)
                elif prior.exists():
                    prior.unlink()
            raise
    finally:
        lock.rmdir()
    return history


def publish_note_edits(chords_path: Path, patch: Dict[str, Any], *,
                       audio: Optional[Path] = None, lang: str = "zh-CN",
                       render: bool = True) -> Path:
    chords_path = chords_path.resolve()
    if not chords_path.name.endswith(CHORDS_SUFFIX):
        raise ValueError("Target must be a .chords.json file")
    stem = chords_path.name.removesuffix(CHORDS_SUFFIX)
    root = chords_path.parent
    trans_path = root / f"{stem}.transcription.json"
    if not trans_path.is_file():
        raise ValueError(f"Missing transcription file: {trans_path}")

    chords_doc = read(chords_path)
    trans_doc = read(trans_path)
    voices_path = root / f"{stem}.voices.json"
    voices_doc = read(voices_path) if voices_path.is_file() else None
    struct_path = root / f"{stem}.struct.json"

    revision = uuid4().hex[:12]
    parent_sha = source_id(trans_path)
    updated_trans, updated_voices, touched_stems = apply_note_patch(
        trans_doc, voices_doc, patch, revision, parent_sha)

    if "bass" in touched_stems:
        bass_notes = (updated_voices or {}).get("bass", {}).get("notes") or [
            {"start": float(n["start"]), "end": float(n["end"]), "midi": int(n["midi"])}
            for n in updated_trans["notes"] if str(n.get("stem", "")) == "bass"
        ]
        updated_chords = _recompute_chords_bass_inversions(chords_doc, bass_notes)
    else:
        updated_chords = deepcopy(chords_doc)

    if updated_chords.get("transcription"):
        updated_chords["transcription"]["notes_total"] = len(updated_trans["notes"])
        updated_chords["transcription"]["stems"] = {
            k: v.get("notes") for k, v in (updated_trans.get("stems") or {}).items()
        }
    updated_chords["note_edit"] = updated_trans["note_edit"]
    resolved_audio = _resolve_audio(updated_chords, audio)

    with TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)
        reused = set()
        if struct_path.is_file():
            shutil.copy2(struct_path, stage / struct_path.name)
            reused.add(struct_path.name)
        atomic_write_json(stage / trans_path.name, updated_trans)
        if updated_voices is not None:
            atomic_write_json(stage / voices_path.name, updated_voices)
        elif voices_path.is_file():
            shutil.copy2(voices_path, stage / voices_path.name)
            reused.add(voices_path.name)

        _rebuild_downstream(stage, root, stem, updated_chords, resolved_audio,
                            lang=lang, render=render, rebuild_transcription_score=True)
        produced = sorted(
            p.relative_to(stage) for p in stage.rglob("*")
            if p.is_file() and p.name not in reused and (p.name.startswith(stem + ".") or p.parts[-2] == "audio")
        )
        return _atomic_swap_with_history(root, stage, stem, NOTE_HISTORY_DIR, revision,
                                         patch, produced, lang=lang)


def publish_meter_edits(chords_path: Path, patch: Dict[str, Any], *,
                        audio: Optional[Path] = None, lang: str = "zh-CN",
                        render: bool = True) -> Path:
    chords_path = chords_path.resolve()
    if not chords_path.name.endswith(CHORDS_SUFFIX):
        raise ValueError("Target must be a .chords.json file")
    stem = chords_path.name.removesuffix(CHORDS_SUFFIX)
    root = chords_path.parent
    struct_path = root / f"{stem}.struct.json"
    if not struct_path.is_file():
        raise ValueError(f"Missing structure file: {struct_path}")

    chords_doc = read(chords_path)
    struct_doc = read(struct_path)
    voices_path = root / f"{stem}.voices.json"
    trans_path = root / f"{stem}.transcription.json"

    revision = uuid4().hex[:12]
    parent_sha = source_id(struct_path)
    updated_struct = apply_meter_patch(struct_doc, patch, revision, parent_sha)
    updated_chords = _recompute_chords_bar_beat_and_meter(chords_doc, updated_struct)
    updated_chords["meter_edit"] = updated_struct["meter_edit"]
    resolved_audio = _resolve_audio(updated_chords, audio)

    with TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp)
        reused = set()
        atomic_write_json(stage / struct_path.name, updated_struct)
        for p in (voices_path, trans_path):
            if p.is_file():
                shutil.copy2(p, stage / p.name)
                reused.add(p.name)

        _rebuild_downstream(stage, root, stem, updated_chords, resolved_audio,
                            lang=lang, render=render, rebuild_transcription_score=True)
        produced = sorted(
            p.relative_to(stage) for p in stage.rglob("*")
            if p.is_file() and p.name not in reused and (p.name.startswith(stem + ".") or p.parts[-2] == "audio")
        )
        return _atomic_swap_with_history(root, stage, stem, METER_HISTORY_DIR, revision,
                                         patch, produced, lang=lang)


def _restore_from_history(chords_path: Path, history_subdir: str, edit_key: str) -> Path:
    chords_path = chords_path.resolve()
    stem = chords_path.name.removesuffix(CHORDS_SUFFIX)
    root = chords_path.parent
    current = read(chords_path)
    revision = (current.get(edit_key) or {}).get("revision", "")
    if not revision or len(revision) != 12 or any(c not in "0123456789abcdef" for c in revision):
        raise ValueError(f"No saved {edit_key} revision to restore")
    backup_dir = root / history_subdir / stem / revision
    if not backup_dir.is_dir():
        raise ValueError(f"Missing backup directory: {backup_dir}")

    restored = []
    for item in sorted(backup_dir.rglob("*")):
        if not item.is_file() or item.name == "edit.json":
            continue
        rel = item.relative_to(backup_dir)
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.restore.tmp")
        shutil.copy2(item, tmp)
        os.replace(tmp, dest)
        restored.append(rel)
    if not restored:
        raise ValueError(f"Backup directory contained no restorable files: {backup_dir}")
    return backup_dir


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("chords", type=Path, help="现有分析的 <name>.chords.json")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--apply-notes", type=Path, help="应用 note-edits-v1 音符修订 JSON")
    group.add_argument("--apply-meter", type=Path, help="应用 meter-edits-v1 或 meter-map 拍网格修订 JSON")
    group.add_argument("--restore-notes", action="store_true", help="回滚最近一次音符修订")
    group.add_argument("--restore-meter", action="store_true", help="回滚最近一次拍网格修订")
    ap.add_argument("--audio", type=Path, help="可选原录音路径(用于重渲染谱面/播放器)")
    ap.add_argument("--no-render", action="store_true", help="只更新 JSON/LAB/报告,跳过谱面与播放器重渲染")
    ap.add_argument("--lang", default="zh-CN", choices=["zh-CN", "en"])
    args = ap.parse_args()

    if args.apply_notes:
        patch = read(args.apply_notes)
        history = publish_note_edits(args.chords, patch, audio=args.audio, lang=args.lang, render=not args.no_render)
        print(f"Published note edits -> backup: {history}")
    elif args.apply_meter:
        patch = read(args.apply_meter)
        history = publish_meter_edits(args.chords, patch, audio=args.audio, lang=args.lang, render=not args.no_render)
        print(f"Published meter edits -> backup: {history}")
    elif args.restore_notes:
        backup = _restore_from_history(args.chords, NOTE_HISTORY_DIR, "note_edit")
        print(f"Restored note revision from: {backup}")
    elif args.restore_meter:
        backup = _restore_from_history(args.chords, METER_HISTORY_DIR, "meter_edit")
        print(f"Restored meter revision from: {backup}")

    stem = args.chords.name.removesuffix(CHORDS_SUFFIX)
    check = verify_track_artifacts(args.chords.parent, stem)
    if not check["ok"]:
        print(f"[WARN] artifact check issues: {check['issues']}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
