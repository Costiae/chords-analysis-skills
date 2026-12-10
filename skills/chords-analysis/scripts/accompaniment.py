"""Reduce strongly correlated spill between aligned piano and guitar estimates."""

from pathlib import Path
import shutil
from tempfile import mkdtemp


def transfer_shared_signal(piano, guitar):
    """Return a signal to move from guitar to piano where one source dominates."""
    import librosa
    import numpy as np
    from scipy.ndimage import uniform_filter

    n_fft, hop = 4096, 1024
    keys = librosa.stft(piano.T, n_fft=n_fft, hop_length=hop)
    strings = librosa.stft(guitar.T, n_fft=n_fft, hop_length=hop)

    def smooth(values):
        return uniform_filter(values.mean(axis=0), size=(3, 5))

    key_power = smooth(np.abs(keys) ** 2)
    string_power = smooth(np.abs(strings) ** 2)
    cross_power = smooth((keys * strings.conj()).real)
    coherence = cross_power / np.sqrt(np.maximum(key_power * string_power, 1e-12))
    strength = np.clip((coherence - .82) / .14, 0, 1)

    def dominant(major, minor):
        # Start at a 6 dB energy advantage, with full weight around 10 dB.
        return np.clip((major / np.maximum(minor, 1e-8) - 4) / 6, 0, 1)

    reassigned = .75 * strength * (dominant(key_power, string_power) * strings
                                   - dominant(string_power, key_power) * keys)
    return librosa.istft(reassigned, hop_length=hop, length=len(piano)).T


def refine_accompaniment(piano, guitar, outdir):
    """Write aligned review stems and conserve the original piano/guitar sum."""
    import numpy as np
    import soundfile as sf

    directory = outdir / ".reviewed-stems"
    directory.mkdir(parents=True, exist_ok=True)
    take = Path(mkdtemp(prefix="accompaniment-", dir=directory))
    paths = {"piano": take / "piano.wav", "guitar": take / "guitar.wav"}
    moved = energy_piano = energy_guitar = 0.0
    try:
        with sf.SoundFile(piano) as keys, sf.SoundFile(guitar) as strings:
            sr, frames, channels = keys.samplerate, keys.frames, keys.channels
            if (sr, frames, channels) != (strings.samplerate, strings.frames, strings.channels):
                raise ValueError("Piano and guitar need the same sample rate, length and channels")
            block_size, padding = sr * 12, sr // 3
            with sf.SoundFile(paths["piano"], "w", sr, channels, subtype="FLOAT") as clean_keys, \
                    sf.SoundFile(paths["guitar"], "w", sr, channels, subtype="FLOAT") as clean_strings:
                for start in range(0, frames, block_size):
                    end = min(frames, start + block_size)
                    left = max(0, start - padding)
                    count = min(frames, end + padding) - left
                    keys.seek(left)
                    strings.seek(left)
                    first = keys.read(count, dtype="float32", always_2d=True)
                    second = strings.read(count, dtype="float32", always_2d=True)
                    center = slice(start - left, end - left)
                    transfer = transfer_shared_signal(first, second)[center]
                    moved += float(np.sum(transfer ** 2, dtype=np.float64))
                    energy_piano += float(np.sum(first[center] ** 2, dtype=np.float64))
                    energy_guitar += float(np.sum(second[center] ** 2, dtype=np.float64))
                    clean_keys.write(first[center] + transfer)
                    clean_strings.write(second[center] - transfer)
    except BaseException:
        shutil.rmtree(take, ignore_errors=True)
        raise
    return paths, {"method": "coherent-stem-redistribution", "frames": frames, "sample_rate": sr,
                   "moved_rms_ratio": {stem: round((moved / energy) ** .5, 5) if energy else 0.0
                                       for stem, energy in (("piano", energy_piano), ("guitar", energy_guitar))}}
