#!/usr/bin/env python3
"""Detect instrument families from audio and select a transcription profile."""

import argparse
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from separation import cached_separation, source_id


INSTRUMENTATION_SUFFIX = ".instrumentation.json"
MODEL = "yamnet-instrumentation"
SAMPLE_RATE = 16000
MEL_HOP = 160
PATCH_FRAMES = 96
PATCH_HOP = 48

FAMILIES = {
    "vocals": ("Singing", "Choir", "Child singing", "Rapping", "Humming"),
    "piano": ("Piano", "Electric piano"),
    "guitar": ("Guitar", "Electric guitar", "Acoustic guitar", "Steel guitar, slide guitar"),
    "bass": ("Bass guitar", "Double bass"),
    "drums": ("Drum kit", "Drum machine", "Drum", "Snare drum", "Bass drum", "Cymbal", "Hi-hat"),
    "keys": ("Organ", "Electronic organ", "Hammond organ", "Synthesizer", "Harpsichord"),
    "strings": ("Bowed string instrument", "String section", "Violin, fiddle", "Cello"),
    "brass": ("Brass instrument", "French horn", "Trumpet", "Trombone"),
    "winds": ("Wind instrument, woodwind instrument", "Flute", "Saxophone", "Clarinet", "Harmonica"),
    "plucked": ("Banjo", "Sitar", "Mandolin", "Zither", "Ukulele", "Harp"),
    "percussion": ("Timpani", "Tabla", "Tambourine", "Mallet percussion", "Marimba, xylophone",
                   "Glockenspiel", "Vibraphone", "Steelpan"),
}
STANDARD_STEMS = ("vocals", "bass", "drums", "other")
DETAILED_STEMS = (*STANDARD_STEMS, "guitar", "piano")


@lru_cache(maxsize=1)
def model_session():
    import onnxruntime as ort

    from models import dest_for, load_manifest, sha256_of

    model = load_manifest()["models"][MODEL]
    artifact, = model["artifacts"]
    archive = dest_for(artifact, model)
    if not archive.is_file() or sha256_of(archive) != artifact["sha256"]:
        raise FileNotFoundError("YAMNet model is unavailable or failed its checksum")
    temporary = TemporaryDirectory(dir=archive.parent)
    try:
        work = Path(temporary.name)
        directory = "yamnet-onnx-float"
        with ZipFile(archive) as bundle:
            for name in ("yamnet.onnx", "yamnet.data"):
                with bundle.open(f"{directory}/{name}") as source, (work / name).open("wb") as target:
                    copyfileobj(source, target)
            labels = bundle.read(f"{directory}/labels.txt").decode("utf-8").splitlines()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        session = ort.InferenceSession(str(work / "yamnet.onnx"), sess_options=options,
                                       providers=["CPUExecutionProvider"])
        return session, labels, temporary
    except Exception:
        temporary.cleanup()
        raise


def audio_scores(audio, session, labels):
    """Analyze overlapping 0.96 s patches on the original recording timeline."""
    import librosa
    import numpy as np
    from scipy.special import expit

    signal, _ = librosa.load(str(audio), sr=SAMPLE_RATE, mono=True)
    if not signal.size or not np.isfinite(signal).all():
        raise ValueError("Audio contains no finite samples")
    duration = signal.size / SAMPLE_RATE
    padded = np.pad(signal, (0, max(0, PATCH_FRAMES * MEL_HOP - signal.size)))
    # Qualcomm's YAMNet export takes log mel magnitude, with centered Hann STFT.
    mel = librosa.feature.melspectrogram(y=padded, sr=SAMPLE_RATE, n_fft=512, win_length=400,
                                        hop_length=MEL_HOP, pad_mode="reflect", power=1,
                                        n_mels=64, fmin=125, fmax=7500, htk=True, norm=None)
    features = np.log(mel.T + 0.001)
    last = max(0, len(features) - PATCH_FRAMES)
    starts = sorted(set(range(0, last + 1, PATCH_HOP)) | {last})
    size = PATCH_FRAMES * MEL_HOP
    levels = [float(np.sqrt(np.mean(padded[start * MEL_HOP:start * MEL_HOP + size] ** 2)))
              for start in starts]
    floor = max(1e-5, max(levels) * .025)
    label_index = {label: i for i, label in enumerate(labels)}
    indices = {family: [label_index[label] for label in variants]
               for family, variants in FAMILIES.items()}
    inputs = session.get_inputs()[0].name
    patches = []
    for start, level in zip(starts, levels):
        if level < floor:
            continue
        patch = features[start:start + PATCH_FRAMES].reshape(1, 1, PATCH_FRAMES, 64)
        # The pinned Qualcomm graph returns logits despite its class_scores name.
        scores = expit(session.run(None, {inputs: patch})[0][0])
        families = {family: float(np.max(scores[ids])) for family, ids in indices.items()}
        # The AudioSet Guitar tag also fires on bass guitar.
        guitar = indices["guitar"]
        families["guitar"] = max(float(np.max(scores[guitar[1:]])),
                                 min(families["guitar"], 1 - families["bass"]))
        patches.append({"start": round(start * MEL_HOP / SAMPLE_RATE, 3),
                        "end": round(min(duration, (start + PATCH_FRAMES) * MEL_HOP / SAMPLE_RATE), 3),
                        "scores": {key: round(value, 4) for key, value in families.items()}})
    return duration, patches


def infer_ensemble(patches):
    """Require recurring evidence for a family, and stronger evidence for a solo."""
    from statistics import median

    findings = []
    winners = Counter(max(patch["scores"], key=patch["scores"].get) for patch in patches)
    for family in FAMILIES:
        values = [patch["scores"].get(family, 0) for patch in patches]
        if not values:
            continue
        coverage = sum(score >= .25 for score in values) / len(values)
        strong = sum(score >= .5 for score in values)
        findings.append({"family": family, "median_score": round(median(values), 4),
                         "peak_score": round(max(values), 4), "active_share": round(coverage, 4),
                         "dominant_share": round(winners[family] / len(values), 4),
                         "detected": (coverage >= .15 and max(values) >= .35) or strong >= 3})
    findings.sort(key=lambda item: (item["active_share"], item["median_score"]), reverse=True)
    detected = [item for item in findings if item["detected"]]
    if (len(detected) == 1 and detected[0]["active_share"] >= .55
            and detected[0]["dominant_share"] >= .8 and detected[0]["median_score"] >= .30):
        family = detected[0]["family"]
        if family in ("drums", "percussion"):
            ensemble, profile = "percussion", "standard"
        else:
            ensemble, profile = "solo-candidate", "mix"
        return findings, ensemble, profile
    families = {item["family"] for item in detected}
    if len(detected) >= 2:
        profile = "detailed" if families.intersection(("piano", "guitar")) else "standard"
        return findings, "mixed", profile
    return findings, "uncertain", "detailed" if patches else "mix"


def analyze(audio):
    digest = source_id(audio)
    report = {"schema": "instrumentation-v1", "source_sha256": digest,
              "backend": "yamnet-audioset-onnx", "status": "unavailable",
              "ensemble": "uncertain", "recommended_profile": "mix", "families": [], "windows": []}
    try:
        session, labels, _ = model_session()
        duration, patches = audio_scores(audio, session, labels)
        findings, ensemble, profile = infer_ensemble(patches)
    except (ImportError, OSError, RuntimeError, ValueError, KeyError) as exc:
        report["reason"] = str(exc)
        return report
    if source_id(audio) != digest:
        raise ValueError("Audio changed during instrumentation analysis")
    return {**report, "status": "analyzed", "duration_sec": round(duration, 3), "families": findings,
            "ensemble": ensemble, "recommended_profile": profile, "windows": patches}


def select_profile(report, requested="auto", *, skip_stems=False):
    profile = report["recommended_profile"] if requested == "auto" else requested
    if skip_stems:
        profile = "mix"
    detected = [item["family"] for item in report["families"] if item["detected"]]
    return {"requested_profile": requested, "profile": profile,
            "stems": list({"mix": ("mix",), "standard": STANDARD_STEMS, "detailed": DETAILED_STEMS}[profile]),
            "separation_models": list({"mix": (), "standard": ("htdemucs",),
                                       "detailed": ("htdemucs", "htdemucs_6s")}[profile]),
            "piano_solo": requested == "auto" and profile == "mix" and report["ensemble"] == "solo-candidate"
            and detected == ["piano"]}


def check_stems(audio, outdir, report):
    """Add evidence from aligned stems. Keep the original mix classification and route."""
    if report["status"] != "analyzed" or report["routing"]["profile"] == "mix":
        return {}
    candidates = {}
    for model in report["routing"]["separation_models"]:
        cached = cached_separation(audio, outdir, model, digest=report["source_sha256"])
        if not cached:
            continue
        _, stems, _ = cached
        for name, path in stems.items():
            if name == "other" and name in candidates:
                candidates["four_source_other"] = candidates[name]
            if name not in candidates or name in ("piano", "guitar", "other"):
                candidates[name] = (model, path)

    evidence = {}
    for name, (model, path) in candidates.items():
        try:
            session, labels, _ = model_session()
            _, patches = audio_scores(path, session, labels)
            families, _, _ = infer_ensemble(patches)
            expected = next((family for family in families if family["family"] == name), None)
            evidence[name] = {"model": model, "audio": path.relative_to(outdir).as_posix(),
                              "windows_analyzed": len(patches), "families": families,
                              "expected_family_supported": (bool(expected and expected["detected"])
                                                            if name in FAMILIES else None)}
        except (ImportError, OSError, RuntimeError, ValueError, KeyError) as exc:
            evidence[name] = {"model": model, "error": str(exc)}
    return evidence


def write_report(audio, outdir, report):
    outdir.mkdir(parents=True, exist_ok=True)
    path = outdir / (audio.stem + INSTRUMENTATION_SUFFIX)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path)
    parser.add_argument("--outdir", type=Path, default=Path("out"))
    parser.add_argument("--check-stems", action="store_true", help="Also classify existing aligned stems")
    args = parser.parse_args()
    report = analyze(args.audio)
    report["routing"] = select_profile(report)
    if args.check_stems:
        report["stem_evidence"] = check_stems(args.audio, args.outdir, report)
    print(write_report(args.audio, args.outdir, report))
    return 0 if report["status"] == "analyzed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
