#!/usr/bin/env python3
"""Benchmark transcription candidates against independently annotated clips."""

import argparse
import json
import math
import subprocess
from bisect import bisect_left, bisect_right
from time import perf_counter
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory


def midi_role(program):
    for start, end, name in ((0, 7, "piano"), (24, 31, "guitar"), (32, 39, "bass"), (52, 54, "vocals")):
        if start <= program <= end:
            return name
    return f"program-{program}"


def load_notes(path, roles=None):
    roles = roles or {}
    if path.suffix.lower() in (".mid", ".midi"):
        import pretty_midi

        records = [{"start": n.start, "end": n.end, "midi": n.pitch,
                    "stem": ("drums" if i.is_drum else roles.get(i.name) or midi_role(i.program))}
                   for i in pretty_midi.PrettyMIDI(str(path)).instruments for n in i.notes]
    else:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        records = doc["notes"] if isinstance(doc, dict) else doc
    result = defaultdict(list)
    for n in records:
        instrument = n.get("instrument") or n.get("stem") or "mix"
        start, end, midi = float(n["start"]), float(n["end"]), n["midi"]
        if type(midi) is not int or not 0 <= midi <= 127 or not all(map(math.isfinite, (start, end))) or not 0 <= start < end:
            raise ValueError(f"Invalid note in {path}: {n}")
        result[roles.get(instrument, instrument)].append((start, end, midi))
    return result


def scores(matches, predicted, reference):
    return {"matches": matches, "predicted": predicted, "reference": reference,
            "precision": matches / predicted if predicted else None,
            "recall": matches / reference if reference else None,
            "f1": (2 * matches / (predicted + reference)) if predicted + reference else None}


def compare_notes(reference, estimated, onset_tolerance, drums=False):
    import mir_eval
    import numpy as np

    intervals = lambda notes: np.asarray([(a, b) for a, b, _ in notes], dtype=float).reshape((-1, 2))
    frequencies = lambda notes: np.asarray([440 * 2 ** ((p - 69) / 12) for _, _, p in notes])
    def match(offset):
        if not reference or not estimated:
            return []
        return mir_eval.transcription.match_notes(intervals(reference), frequencies(reference),
                                                   intervals(estimated), frequencies(estimated),
                                                   onset_tolerance=onset_tolerance, offset_ratio=offset)
    onset = match(None)
    report = {"pitch_onset": scores(len(onset), len(estimated), len(reference))}
    report["mean_onset_error_seconds"] = (sum(abs(reference[i][0] - estimated[j][0]) for i, j in onset) / len(onset)
                                          if onset else None)
    if drums:
        drum_ids = {p for _, _, p in reference + estimated}
        report["drum_classes"] = {}
        for pitch in sorted(drum_ids):
            matches = sum(reference[i][2] == pitch for i, _ in onset)
            report["drum_classes"][pitch] = scores(matches, sum(n[2] == pitch for n in estimated),
                                                   sum(n[2] == pitch for n in reference))
    else:
        report["with_offsets"] = scores(len(match(.2)), len(estimated), len(reference))
        matched_ref, matched_est = {i for i, _ in onset}, {j for _, j in onset}
        missed = sorted(n for i, n in enumerate(reference) if i not in matched_ref)
        extra = sorted(n for i, n in enumerate(estimated) if i not in matched_est)
        extra_starts, used = [n[0] for n in extra], set()
        for start, _, pitch in missed:
            lo = bisect_left(extra_starts, start - onset_tolerance)
            hi = bisect_right(extra_starts, start + onset_tolerance)
            choices = [j for j in range(lo, hi) if j not in used and extra[j][2] != pitch and (extra[j][2] - pitch) % 12 == 0]
            if choices:
                used.add(min(choices, key=lambda j: abs(extra[j][0] - start)))
        report["octave_error_candidates"] = len(used)
    return report


def evaluate(manifest, output, onset_tolerance=.05, mt3_bin=None, adtof_bin=None):
    spec = json.loads(manifest.read_text(encoding="utf-8-sig"))
    if spec.get("schema") != "transcription-benchmark-v1" or not spec.get("clips"):
        raise ValueError("Expected a transcription-benchmark-v1 manifest containing labeled clips")
    root = manifest.parent
    reports, totals = [], defaultdict(Counter)
    seen, coverage = set(), defaultdict(list)
    for clip in spec["clips"]:
        clip_id = clip["id"]
        if clip_id in seen or not clip["annotation_source"].strip():
            raise ValueError("Each clip needs a unique id and an independent annotation source")
        seen.add(clip_id)
        reference_path = root / clip["reference"]
        reference = load_notes(reference_path, clip.get("reference_roles"))
        predictions = {name: root / path for name, path in clip.get("predictions", {}).items()}
        runtimes, errors = {}, {}
        models = [("yourmt3", mt3_bin), ("adtof", adtof_bin)]
        for model, executable in models:
            if executable is None:
                continue
            candidate = output.parent / f"{output.stem}.{model}-{len(seen)}.mid"
            if candidate.exists():
                raise FileExistsError(f"Existing model output: {candidate}")
            audio = root / clip["audio"]
            started = perf_counter()
            try:
                with TemporaryDirectory(dir=output.parent) as temporary:
                    draft = Path(temporary) / "output.mid"
                    if model == "adtof":
                        drum_audio = root / clip["drum_audio"] if clip.get("drum_audio") else audio
                        argv = ["--audio", str(drum_audio), "--out", str(draft), "--device", "cpu"]
                    else:
                        argv = ["transcribe", str(audio), "-o", str(draft), "-m", "yourmt3", "--device", "cpu"]
                    subprocess.run([str(executable), *argv], check=True, timeout=900)
                    with draft.open("rb") as midi_file:
                        if midi_file.read(4) != b"MThd":
                            raise ValueError("Model did not emit a MIDI file")
                    draft.replace(candidate)
                predictions[model] = candidate
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                errors[model] = f"{type(exc).__name__}: {exc}"
            runtimes[model] = round(perf_counter() - started, 3)
        if not predictions and not errors:
            raise ValueError(f"No candidate predictions for clip {clip_id}")
        report = {"id": clip_id, "annotation_source": clip["annotation_source"], "predictions": {},
                  "inference_seconds": runtimes, "inference_errors": errors}
        for model, path in predictions.items():
            if path.resolve() == reference_path.resolve():
                raise ValueError(f"Reference and candidate must be separate files for clip {clip_id}")
            estimated = load_notes(path, clip.get("prediction_roles", {}).get(model))
            coverage[model].append(clip_id)
            tracks = {}
            roles = clip.get("prediction_scope", {}).get(model, ["drums"] if model == "adtof" else None)
            drum_map = clip.get("drum_map", {})
            for role in sorted(set(roles) if roles is not None else set(reference) | set(estimated)):
                ref, est = reference[role], estimated[role]
                if role == "drums" and drum_map:
                    ref = [(a, b, int(drum_map.get(str(p), p))) for a, b, p in ref]
                    est = [(a, b, int(drum_map.get(str(p), p))) for a, b, p in est]
                values = compare_notes(ref, est, onset_tolerance, drums=role == "drums")
                tracks[role] = values
                for metric in ("pitch_onset", "with_offsets"):
                    if metric in values:
                        scores_for_metric = values[metric]
                        totals[model, role, metric].update({k: scores_for_metric[k] for k in
                                                            ("matches", "predicted", "reference")})
            report["predictions"][model] = tracks
        reports.append(report)
    return {"schema": "transcription-benchmark-report-v1", "onset_tolerance_seconds": onset_tolerance,
            "clips": reports, "model_coverage": dict(coverage),
            "aggregate": [dict(model=model, role=role, metric=metric, **scores(**counts))
                                           for (model, role, metric), counts in sorted(totals.items())]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--onset-tolerance", type=float, default=.05)
    parser.add_argument("--mt3-bin", type=Path, help="mt3-infer executable in an independent environment")
    parser.add_argument("--adtof-bin", type=Path, help="Optional ADTOF PyTorch CLI executable")
    args = parser.parse_args()
    if not math.isfinite(args.onset_tolerance) or args.onset_tolerance <= 0:
        parser.error("onset tolerance must be finite and positive")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        report = evaluate(args.manifest, args.output, args.onset_tolerance, args.mt3_bin, args.adtof_bin)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2, ensure_ascii=False)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"{exc}\n")
    print(args.output)
    if any(clip["inference_errors"] for clip in report["clips"]):
        parser.exit(2, "Some candidate models failed. The report contains the available comparisons.\n")


if __name__ == "__main__":
    main()
