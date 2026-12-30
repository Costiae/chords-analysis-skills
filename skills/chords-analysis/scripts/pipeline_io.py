#!/usr/bin/env python3
"""Atomic artifact writes, run manifests, and output consistency checks."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from typing import Any, Dict, Optional

RUN_MANIFEST_SCHEMA = "pipeline-run-v1"
RUN_MANIFEST_SUFFIX = ".run.json"
ARTIFACT_CHECK_SCHEMA = "artifact-check-v1"

ARTIFACT_SPECS = (
    ("chords", ".chords.json", "chords-v1", ("song", "chords", "stats")),
    ("raw", ".raw.json", None, ("song", "chords")),
    ("struct", ".struct.json", None, ("beats",)),
    ("voices", ".voices.json", "voices-v1", ("melody", "bass")),
    ("quality", ".quality.json", None, ("chords",)),
    ("transcription", ".transcription.json", "transcription-v1", ("notes", "stems")),
    ("instrumentation", ".instrumentation.json", "instrumentation-v1", ("ensemble", "families")),
    ("localkeys", ".localkeys.json", "localkeys-v1", ("breaks", "events")),
    ("materials", ".materials.json", "materials-v1", ("segments", "materials")),
    ("score", ".score.json", "score-v1", ("bars", "parts", "checks")),
    ("run", RUN_MANIFEST_SUFFIX, RUN_MANIFEST_SCHEMA, ("run_id", "status", "stages")),
)


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> Path:
    """Write text to a temporary file in the same directory and atomically replace path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding=encoding,
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        return path
    except Exception:
        if tmp_path is not None:
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def atomic_write_json(path: Path, payload: Any, *, indent: int = 2,
                      trailing_newline: bool = True) -> Path:
    text = json.dumps(payload, ensure_ascii=False, indent=indent)
    if trailing_newline:
        text += "\n"
    return atomic_write_text(path, text, encoding="utf-8")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def generate_run_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{secrets.token_hex(3)}"


def file_sha256(path: Path) -> Optional[str]:
    """Return lowercase SHA-256 hex digest for a non-empty file, else None."""
    path = Path(path)
    if not path.is_file():
        return None
    size = path.stat().st_size
    if size <= 0:
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def extract_source_sha256(doc: Any) -> Optional[str]:
    if not isinstance(doc, dict):
        return None
    if doc.get("source_sha256"):
        return str(doc["source_sha256"])
    song = doc.get("song")
    if isinstance(song, dict) and song.get("source_sha256"):
        return str(song["source_sha256"])
    inp = doc.get("input")
    if isinstance(inp, dict) and inp.get("source_sha256"):
        return str(inp["source_sha256"])
    return None


def verify_track_artifacts(outdir: Path, stem: str,
                           expected_sha256: Optional[str] = None) -> Dict[str, Any]:
    """Verify schema, required fields, and recording SHA-256 across a track's JSON sidecars."""
    outdir = Path(outdir)
    loaded: Dict[str, Any] = {}
    files: Dict[str, Dict[str, Any]] = {}
    issues = []

    for key, suffix, expected_schema, required_keys in ARTIFACT_SPECS:
        path = outdir / f"{stem}{suffix}"
        if not path.is_file():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            files[key] = {"file": path.name, "status": "invalid_json", "error": str(exc)}
            issues.append(f"{path.name}: invalid JSON ({exc})")
            continue
        if not isinstance(doc, dict):
            files[key] = {"file": path.name, "status": "schema_error", "error": "root must be object"}
            issues.append(f"{path.name}: root JSON value is not an object")
            continue
        loaded[key] = (path, doc, expected_schema, required_keys)

    if expected_sha256 is None:
        for preferred in ("chords", "raw", "run"):
            if preferred in loaded:
                expected_sha256 = extract_source_sha256(loaded[preferred][1])
                if expected_sha256:
                    break

    for key, (path, doc, expected_schema, required_keys) in loaded.items():
        actual_schema = doc.get("schema")
        missing = [field for field in required_keys if field not in doc]
        sha = extract_source_sha256(doc)
        entry: Dict[str, Any] = {
            "file": path.name,
            "schema": actual_schema,
            "source_sha256": sha,
        }
        if expected_schema and actual_schema != expected_schema:
            entry["status"] = "schema_error"
            entry["error"] = f"expected schema {expected_schema!r}, got {actual_schema!r}"
            issues.append(f"{path.name}: {entry['error']}")
        elif missing:
            entry["status"] = "schema_error"
            entry["error"] = f"missing required keys: {', '.join(missing)}"
            issues.append(f"{path.name}: {entry['error']}")
        elif expected_sha256 and sha and sha != expected_sha256:
            entry["status"] = "sha256_mismatch"
            entry["error"] = f"fingerprint {sha[:12]} differs from expected {expected_sha256[:12]}"
            issues.append(f"{path.name}: {entry['error']}")
        elif expected_sha256 and not sha:
            entry["status"] = "unverified"
        else:
            entry["status"] = "ok"
        files[key] = entry

    return {
        "schema": ARTIFACT_CHECK_SCHEMA,
        "outdir": str(outdir),
        "stem": stem,
        "expected_sha256": expected_sha256,
        "ok": len(issues) == 0,
        "issues": issues,
        "files": files,
    }


def _infer_stem(path: Path) -> str:
    name = path.name
    for _, suffix, _, _ in ARTIFACT_SPECS:
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return path.stem


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    verify_cmd = sub.add_parser("verify", help="Verify schema and SHA-256 consistency of track outputs")
    verify_cmd.add_argument("target", type=Path, help="Path to <name>.chords.json (or another sidecar)")
    verify_cmd.add_argument("--audio", type=Path, help="Optional original audio to cross-check SHA-256")
    args = parser.parse_args()

    target = args.target
    outdir = target.parent
    stem = _infer_stem(target)
    expected = file_sha256(args.audio) if args.audio else None
    report = verify_track_artifacts(outdir, stem, expected_sha256=expected)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
