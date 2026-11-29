#!/usr/bin/env python3
"""Render a directly readable PDF from its editable MusicXML source."""

import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from band_score import musescore_binary


def render_pdf(source, executable):
    source = Path(source).resolve(strict=True)
    destination = source.with_suffix(".pdf")
    with TemporaryDirectory(dir=source.parent) as work:
        temporary = Path(work) / destination.name
        result = subprocess.run(
            [str(executable), "-o", str(temporary), str(source)],
            capture_output=True, text=True, errors="replace", timeout=240,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode or not temporary.is_file():
            detail = result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"
            raise ValueError(f"MuseScore PDF export failed for {source.name}: {detail}")
        with temporary.open("rb") as handle:
            if handle.read(5) != b"%PDF-":
                raise ValueError(f"MuseScore did not produce a PDF for {source.name}")
        temporary.replace(destination)
    print(destination, flush=True)
    return destination


def previews(sources, executable=None):
    """Keep the score usable if optional PDF rendering is unavailable."""
    try:
        resolved = musescore_binary(executable)
    except ValueError as exc:
        print(f"[WARN] Score PDF skipped: {exc}", file=sys.stderr)
        return []
    results = []
    for source in sources:
        try:
            results.append(render_pdf(source, resolved))
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            print(f"[WARN] {exc}", file=sys.stderr)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scores", nargs="+", type=Path)
    parser.add_argument("--musescore-bin", help="MuseScore Studio executable")
    args = parser.parse_args()
    if any(path.suffix.lower() not in (".musicxml", ".mxl") for path in args.scores):
        parser.error("expected .musicxml or .mxl score paths")
    return 0 if len(previews(args.scores, args.musescore_bin)) == len(args.scores) else 2


if __name__ == "__main__":
    sys.exit(main())
