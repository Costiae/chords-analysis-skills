"""Aligned stereo Demucs stems shared by structure, voices, and transcription."""

import hashlib
import json
import shutil
import tempfile
from pathlib import Path

SAMPLE_RATE = 44100
FOUR_STEMS = ("bass", "drums", "other", "vocals")
MODELS = {"htdemucs": FOUR_STEMS, "htdemucs_6s": (*FOUR_STEMS, "guitar", "piano")}


def source_id(audio):
    digest = hashlib.sha256()
    with audio.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def manifest_path(audio, outdir, model, digest):
    return outdir / ".stems" / audio.stem / f"{model}-{digest}" / "manifest.json"


def read_separation(path):
    try:
        import soundfile as sf

        doc = json.loads(path.read_text(encoding="utf-8"))
        names = MODELS[doc["model"]]
        if (doc["schema"] != "separation-v1" or doc["frames"] <= 0
                or doc["sample_rate"] != SAMPLE_RATE or doc["channels"] != 2):
            return None
        stems = {name: path.parent / doc["stems"][name] for name in names}
        for stem in stems.values():
            info = sf.info(stem)
            if (info.frames, info.channels, info.samplerate) != (doc["frames"], 2, SAMPLE_RATE):
                return None
        return doc, stems
    except (ImportError, OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None


def cached_separation(audio, outdir, model="htdemucs", digest=None):
    digest = digest or source_id(audio)
    path = manifest_path(audio, outdir, model, digest)
    cached = read_separation(path)
    if cached is None:
        return None
    doc, stems = cached
    if doc.get("source_sha256") == digest and doc["model"] == model:
        return doc, stems, path
    return None


def separate_stems(audio, outdir, model="htdemucs"):
    import demucs_infer
    import librosa
    import numpy as np
    import soundfile as sf
    import torch

    digest = source_id(audio)
    cached = cached_separation(audio, outdir, model, digest)
    if cached is not None:
        return cached

    path = manifest_path(audio, outdir, model, digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="stems-", dir=path.parent))
    try:
        mix, _ = librosa.load(str(audio), sr=SAMPLE_RATE, mono=False)
        if mix.ndim == 1:
            mix = np.stack((mix, mix))
        if mix.shape[0] != 2 or mix.shape[1] == 0 or not np.isfinite(mix).all():
            raise ValueError("Demucs needs a nonempty, finite mono or stereo recording")
        if source_id(audio) != digest:
            raise ValueError("Audio changed while being decoded")

        print(f"[{audio.name}] separating aligned stereo stems ({model}) ...", flush=True)
        _, separated = demucs_infer.separate_tensor(
            torch.from_numpy(np.ascontiguousarray(mix)), sample_rate=SAMPLE_RATE, model=model)
        stems = {}
        for name in MODELS[model]:
            wave = separated[name].detach().cpu().numpy()
            if wave.shape != mix.shape or not np.isfinite(wave).all():
                raise ValueError(f"{model}/{name} does not match the mix timeline or channels")
            stem = work / f"{name}.wav"
            sf.write(stem, wave.T, SAMPLE_RATE, subtype="FLOAT")
            stems[name] = stem
        doc = {
            "schema": "separation-v1",
            "model": model,
            "source_sha256": digest,
            "sample_rate": SAMPLE_RATE,
            "frames": mix.shape[1],
            "channels": 2,
            "stems": {name: stem.relative_to(path.parent).as_posix() for name, stem in stems.items()},
        }
        draft = work / "manifest.json"
        draft.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        draft.replace(path)
        return doc, stems, path
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
