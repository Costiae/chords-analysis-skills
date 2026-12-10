"""Publish DAW-style chord timeline edits into an existing analysis."""
import argparse
from bisect import bisect_right
from collections import Counter
from copy import deepcopy
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import quote
from uuid import uuid4

import harmony as H
from review_publish import read, run, write
from separation import source_id

SUFFIX = ".chords.json"
SCHEMA = "chord-timeline-edit-v1"


def editor_segments(doc):
    """Make the recording clock continuous, representing any gaps explicitly."""
    duration = float(doc["song"].get("duration_sec") or max(c["end"] for c in doc["chords"]))
    end = round(duration * 1000)
    cursor = 0
    segments = []
    for chord in sorted(doc["chords"], key=lambda c: c["start"]):
        left = max(cursor, min(end, round(chord["start"] * 1000)))
        right = max(left, min(end, round(chord["end"] * 1000)))
        if left > cursor:
            segments.append([cursor, left, "N"])
        if right > left:
            segments.append([left, right, chord["label"]])
        cursor = right
    if cursor < end:
        segments.append([cursor, end, "N"])
    return segments


def chord_symbol(label):
    if label == "N":
        return label
    if not isinstance(label, str):
        raise ValueError("A chord label must be text")
    label = label.strip().replace("♯", "#").replace("♭", "b")
    if label == "N":
        return label
    root, quality = H.parse_label(label)
    if root is None or H.canonical_quality(quality) not in H.QUALITY_INTERVALS:
        raise ValueError(f"Unsupported chord label: {label!r}")
    H.pc_index(root)
    _, bass = H.split_slash(label)
    if bass:
        H.pc_index(bass)
    return f"{root}:{H.canonical_quality(quality)}" + (f"/{bass}" if bass else "")


def apply_patch(doc, patch, digest, structure, revision):
    if patch.get("schema") != SCHEMA or patch.get("source_sha256") != doc["song"].get("source_sha256"):
        raise ValueError("This edit belongs to another recording")
    if patch.get("baseline_sha256") != digest:
        raise ValueError("The analysis changed. Open the latest player before publishing.")
    baseline = editor_segments(doc)
    provided = patch.get("segments")
    if not isinstance(provided, list) or not provided or len(provided) > 50000:
        raise ValueError("Missing or oversized chord timeline")
    duration = baseline[-1][1]
    untouched = {tuple(row) for row in baseline}
    checked = []
    cursor = 0
    for row in provided:
        if (not isinstance(row, list) or len(row) != 3 or
                any(type(t) is not int for t in row[:2]) or not isinstance(row[2], str)):
            raise ValueError("Invalid chord interval")
        left, right, label = row
        if left != cursor or not left < right <= duration:
            raise ValueError("Chord intervals must cover the recording with no overlaps")
        checked.append([left, right, label if tuple(row) in untouched else chord_symbol(label)])
        cursor = right
    if cursor != duration:
        raise ValueError("Chord timeline must end at the recording duration")
    if baseline == checked:
        raise ValueError("No changes to publish")

    result = deepcopy(doc)
    old = sorted(result["chords"], key=lambda c: c["start"])
    by_time = {(round(c["start"] * 1000), min(duration, round(c["end"] * 1000)), c["label"]): c for c in old}
    starts = [c["start"] for c in old]
    beats, downbeats = structure.get("beats") or [], structure.get("downbeats") or []
    sections = (result.get("structure") or {}).get("segments") or []
    output = []
    for left, right, label in checked:
        key = (left, right, label)
        if key in by_time:
            previous = by_time[key]
            output.append(dict(previous, start=left / 1000, end=right / 1000))
            continue
        start = left / 1000
        nearby = old[max(0, bisect_right(starts, start) - 1)]
        section = next((s for s in sections if s["start"] <= start < s["end"]), {})
        bar = bisect_right(downbeats, start + 1e-6)
        beat = (1 + bisect_right(beats, start + 1e-6) - bisect_right(beats, downbeats[bar-1] + 1e-6)
                if bar else None)
        changed = {"start": start, "end": right / 1000, "label": label, "bar": bar or None,
                   "beat": beat, "section": section.get("label", nearby.get("section")),
                   "key_context": section.get("key", nearby.get("key_context")),
                   "confidence": "manual", "bass_pc": None, "bass_share": None}
        if section.get("meter") or nearby.get("meter"):
            changed["meter"] = section.get("meter") or nearby["meter"]
        output.append(changed)
    hist = Counter()
    for c in output:
        hist[c["label"]] += c["end"] - c["start"]
    counts = {label: round(seconds, 1) for label, seconds in hist.most_common()}
    result["stats"] = dict(result.get("stats", {}), total_chords=len(output),
                           chord_histogram=counts, unique_labels=list(counts))
    if result.get("voices"):
        result["voices"]["bass_inversions"] = sum(H.split_slash(c["label"])[1] is not None for c in output)
    result.update(chords=output, timeline_edit={"revision": revision, "parent_sha256": digest,
                                                "source_sha256": patch["source_sha256"]})
    # The older review manifest refers to a previous sequence of chord events.
    result.pop("review_revision", None)
    result.pop("review_cases", None)
    return result


def regenerate(folder, source, doc, *, lang):
    """Render only the descendants of the edited harmony, keeping performed notes."""
    name = source.name.removesuffix(SUFFIX)
    original = source.parent
    audio = Path(doc["song"]["source_file"]).resolve()
    if source_id(audio) != doc["song"]["source_sha256"]:
        raise ValueError("The recording fingerprint differs from the original analysis")
    for suffix in ("struct.json", "voices.json", "transcription.json", "rhythm.struct.json", "performance.mid"):
        src = original / f"{name}.{suffix}"
        if src.is_file() and (not suffix.endswith(".json") or
                              read(src).get("source_sha256") in (None, doc["song"]["source_sha256"])):
            shutil.copy2(src, folder / src.name)
    path = Path(source.name)
    write(folder / path, doc)
    (folder / f"{name}.lab").write_text("\n".join(
        f"{c['start']:.3f}\t{c['end']:.3f}\t{H.to_harte(c['label'])}" for c in doc["chords"]) + "\n",
        encoding="utf-8")
    common = ("--outdir", ".", "--lang", lang)
    for script, suffix in (("06_local_keys.py", "localkeys.md"), ("07_sections.py", "materials.md")):
        options = [] if (original / f"{name}.{suffix}").exists() else ["--json-only"]
        run(folder, script, path, *options, *common)
    run(folder, "04_map.py", path, "--combined", "--local-keys", f"{name}.localkeys.json",
        "--materials", f"{name}.materials.json", *common)
    if (original / f"{name}.map.md").exists():
        run(folder, "04_map.py", path, *common)

    options = []
    rhythm = folder / f"{name}.rhythm.struct.json"
    performance = folder / f"{name}.performance.mid"
    if (performance.is_file() and rhythm.is_file() and (folder / f"{name}.transcription.json").is_file()
            and read(rhythm).get("source_sha256") == doc["song"]["source_sha256"]):
        options.extend(("--struct", rhythm.name, "--performance-midi", performance.name))
    if not any((original / f"{name}.{suffix}.pdf").exists() for suffix in ("lead", "score")):
        options.append("--no-pdf")
    run(folder, "08_score.py", path, "--audio", audio, *options, *common)
    if (original / f"{name}.score-analysis.json").exists():
        alignment = ("--audio", audio) if (original / f"{name}.alignment.json").exists() else ()
        run(folder, "score_workbench.py", f"{name}.score.musicxml", *alignment, *common)
    if (original / f"{name}.review.html").exists():
        run(folder, "09_review.py", path, *common)
    run(folder, "11_player.py", path, "--audio", audio, "--include-review", *common)


def publish(source, patch, *, lang):
    source = source.resolve()
    if not source.name.endswith(SUFFIX):
        raise ValueError("Use the existing .chords.json analysis as the target")
    name = source.name.removesuffix(SUFFIX)
    digest = source_id(source)
    revision = uuid4().hex[:12]
    root = source.parent
    grid_path = root / f"{name}.struct.json"
    grid = read(grid_path) if grid_path.is_file() else {}
    updated = apply_patch(read(source), patch, digest, grid, revision)
    history = root / ".chord-history" / name / revision
    reused = {f"{name}.{ext}" for ext in (
        "struct.json", "voices.json", "transcription.json", "rhythm.struct.json", "performance.mid")}
    with TemporaryDirectory(dir=root) as temp:
        stage = Path(temp)
        regenerate(stage, source, updated, lang=lang)
        # Move generated outputs together and retain a complete undo snapshot.
        new_files = {p.relative_to(stage) for p in stage.rglob("*") if p.is_file() and
                     (p.name.startswith(name + ".") or p.parts[-2] == "audio") and p.name not in reused}
        for suffix in ("lead.musicxml", "lead.mid", "lead.pdf", "score.pdf",
                       "lead.sheet.html", "score.sheet.html"):
            prior = Path(f"{name}.{suffix}")
            if (root / prior).is_file() and prior not in new_files:
                raise ValueError(f"Unable to rebuild {prior}. Existing analysis was kept.")
        targets = sorted(new_files - {Path(source.name)}) + [Path(source.name)]
        index = Path("index.html")
        bundled = (root / index).is_file() and "10_bundle.py" in (root / index).read_text(encoding="utf-8")
        if bundled:
            targets.append(index)
        lock = root / ".chord-edit-lock"
        lock.mkdir()
        replaced = []
        try:
            if source_id(source) != digest:
                raise ValueError("The analysis changed before publication. Reload and retry.")
            history.mkdir(parents=True)
            write(history / "edit.json", patch)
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
                        (stage / index).write_text(page, encoding="utf-8")
                    prior.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(stage / rel, prior)
                    replaced.append(rel)
            except (KeyError, OSError, ValueError):
                for rel in reversed(replaced):
                    backup = history / rel
                    prior = root / rel
                    if backup.is_file():
                        shutil.copy2(backup, prior)
                    else:
                        prior.unlink()
                raise
        finally:
            lock.rmdir()
    return history


def restore_previous(source, *, lang):
    digest = source_id(source)
    current = read(source)
    revision = (current.get("timeline_edit") or {}).get("revision", "")
    if not isinstance(revision, str) or len(revision) != 12 or any(c not in "0123456789abcdef" for c in revision):
        raise ValueError("No saved timeline revision to restore")
    name = source.name.removesuffix(SUFFIX)
    backup = source.parent / ".chord-history" / name / revision / source.name
    previous = read(backup)
    patch = {"schema": SCHEMA, "source_sha256": previous["song"]["source_sha256"],
             "baseline_sha256": digest, "segments": editor_segments(previous)}
    return publish(source, patch, lang=lang)


def serve(source, port, lang):
    source = source.resolve()
    stem = source.name.removesuffix(SUFFIX)
    root = source.parent
    player = root / f"{stem}.player.html"
    if not player.is_file() or source_id(source) not in player.read_text(encoding="utf-8"):
        audio = Path(read(source)["song"]["source_file"]).resolve()
        run(root, "11_player.py", source.name, "--outdir", ".", "--audio", audio,
            "--include-review", "--lang", lang)

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(root), **kwargs)

        def translate_path(self, location):
            local = Path(super().translate_path(location)).resolve()
            if local.is_file() and ((local.parent == root and local.name.startswith(stem + ".")) or
                                    (local.parent == root / "audio" and local.name.startswith(stem + "."))):
                return str(local)
            return str(root / ".missing")

        def reply(self, code, body):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if (self.path != "/save-chord-edits" or self.headers.get("Origin") != f"http://{host}" or
                    self.headers.get("Host") != host):
                return self.reply(403, {"error": "Use the local analysis player"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4_000_000:
                    raise ValueError("Invalid edit size")
                patch = json.loads(self.rfile.read(size))
                if not isinstance(patch, dict):
                    raise ValueError("Expected a chord timeline edit")
                publish(source, patch, lang=lang)
                return self.reply(200, {"ok": True})
            except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
                return self.reply(400, {"error": str(exc)})

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/{quote(stem)}.player.html?edit=1", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chords", type=Path)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--apply", type=Path)
    modes.add_argument("--serve", action="store_true")
    modes.add_argument("--restore-previous", action="store_true")
    parser.add_argument("--port", type=int, default=8765)
    from i18n import add_language_argument
    add_language_argument(parser)
    args = parser.parse_args()
    try:
        if args.serve:
            serve(args.chords, args.port, args.lang)
        elif args.restore_previous:
            print(restore_previous(args.chords, lang=args.lang))
        else:
            print(publish(args.chords, read(args.apply), lang=args.lang))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")
