#!/usr/bin/env python3
"""Band arranging, score compilation, evidence audits, and MuseScore export."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

BAND_SCRIPTS = Path(__file__).resolve().parents[1] / "vendor" / "audio-to-band-score" / "scripts"
TOOLS = {
    "separate": ("separate_audio.py",),
    "build": ("score_events.py", "build"),
    "inspect": ("score_events.py", "inspect"),
    "check-playability": ("score_events.py", "check-playability"),
    "repair-playability": ("score_events.py", "repair-playability"),
    "benchmark-playability": ("benchmark_playability.py",),
    "transcription-evidence": ("transcription_evidence.py",),
    "audit-rhythm": ("rhythm_audit.py",),
    "audit-fidelity": ("fidelity_audit.py",),
    "audit": ("score_tools.py", "audit"),
    "export": ("score_tools.py", "export"),
}


def musescore_binary(explicit=None):
    sys.path.insert(0, str(BAND_SCRIPTS))
    try:
        from score_tools import find_musescore
        try:
            return find_musescore(explicit)
        except ValueError:
            if sys.platform != "win32":
                raise
            for root in filter(None, (os.environ.get("ProgramW6432"), os.environ.get("ProgramFiles"))):
                for name in ("MuseScore 4", "MuseScore Studio 4"):
                    candidate = Path(root) / name / "bin" / "MuseScore4.exe"
                    if candidate.is_file():
                        return candidate
            raise
    finally:
        sys.path.pop(0)


def prepare_evidence(source):
    chords = json.loads(source.read_text(encoding="utf-8"))
    if chords.get("schema") != "chords-v1" or not source.name.endswith(".chords.json"):
        raise ValueError("prepare expects a .chords.json output from the audio analysis")
    song = chords["song"]
    base = source.name.removesuffix(".chords.json")
    sources = {"harmony": str(source.resolve())}
    evidence = {"schema": "band-audio-evidence-v1", "status": "model-candidates",
                "song": song, "chords": chords["chords"], "sources": sources}
    for role, suffix in (("structure", "struct"), ("voices", "voices"),
                         ("transcription", "transcription")):
        path = source.with_name(f"{base}.{suffix}.json")
        if not path.is_file():
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        expected, actual = song.get("source_sha256"), doc.get("source_sha256")
        if expected and actual and expected != actual:
            print(f"Ignored evidence from a different recording: {path}", file=sys.stderr)
            continue
        evidence[role] = doc
        sources[role] = str(path.resolve())
    return evidence


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", *TOOLS))
    if not argv or argv[0] in ("-h", "--help"):
        parser.print_help()
        return 0
    command, *options = argv
    if command == "prepare":
        prepare = argparse.ArgumentParser(prog="band_score.py prepare")
        prepare.add_argument("chords", type=Path)
        prepare.add_argument("--output", required=True, type=Path)
        args = prepare.parse_args(options)
        evidence = prepare_evidence(args.chords)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(args.output)
        return 0
    if command not in TOOLS:
        parser.error(f"unknown command {command!r}")
    script, *prefix = TOOLS[command]
    return subprocess.run([sys.executable, str(BAND_SCRIPTS / script), *prefix, *options]).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
