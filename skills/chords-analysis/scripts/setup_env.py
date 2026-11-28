#!/usr/bin/env python3
"""Cross-platform environment setup for the chords-analysis skill.

madmom 0.16.1 has no wheels and only supports Python <= 3.9
(collections.MutableSequence), with numpy<1.24 (np.float) and setuptools<81
(pkg_resources). So the analysis interpreter must be Python 3.9, whatever the
host's default Python is.

Strategy, in order of preference:
  1. If the current Python is 3.9 -> create `.venv` in the skill directory.
  2. Else if `uv` is available -> `uv python install 3.9` + `uv venv --python 3.9`
     (no admin rights, no conda required, self-contained).
  3. Else if `conda` is available -> create/reuse a conda env with Python 3.9.
  4. Else -> explain and exit non-zero.

Usage:  python setup_env.py [--target-dir DIR]
Prints the interpreter to use for every later step.
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
VENV_DIR = SKILL_DIR / ".venv"

BUILD_DEPS = ["setuptools<81", "wheel", "cython", "numpy<1.24"]


def run(*cmd, **kw):
    print(">", " ".join(str(c) for c in cmd), flush=True)
    return subprocess.run([str(c) for c in cmd], **kw)


def pip(py, *pkgs, **kw):
    return run(py, "-m", "pip", "install", *pkgs, **kw)


def install_all(py: Path):
    pip(py, *BUILD_DEPS, check=True)
    # madmom cannot declare its build deps, and build isolation hides them
    pip(py, "--no-build-isolation", "madmom==0.16.1", check=True)
    pip(py, "-r", SKILL_DIR / "requirements.txt", check=True)


def venv_py(dest: Path) -> Path:
    return dest / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def setup_local_venv() -> Path:
    py = venv_py(VENV_DIR)
    if not py.exists():
        run(sys.executable, "-m", "venv", VENV_DIR, check=True)
    return py


def setup_uv(target: Path) -> Path:
    uv = shutil.which("uv")
    if not uv:
        raise RuntimeError("uv not found")
    py = venv_py(target)
    if not py.exists():
        run(uv, "python", "install", "--no-bin", "3.9", check=True)
        run(uv, "venv", "--managed-python", "--python", "3.9", "--seed", target, check=True)
    return py


def setup_conda(name="chords39") -> Path:
    conda = shutil.which("conda")
    if not conda:
        raise RuntimeError("conda not found")
    envs = Path(os.environ.get("CONDA_PREFIX", Path.home() / "miniconda3")).parent / "envs"
    py = envs / name / ("python.exe" if sys.platform == "win32" else "bin/python")
    if not py.exists():
        run(conda, "create", "-n", name, "python=3.9", "-y", check=True)
    if not py.exists():
        raise RuntimeError(f"cannot locate python for conda env '{name}'")
    return py


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target-dir", default=None,
                    help="venv path for the uv route (default: <cwd>/.venv39)")
    args = ap.parse_args()

    if sys.platform == "darwin":
        if os.uname().machine != "arm64":
            ap.error("macOS deployment needs arm64 Python and PyTorch. Use a native Python on Apple Silicon.")
        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            ap.error("Install FFmpeg and put it on PATH: brew install ffmpeg")

    print(f"host python: {sys.version.split()[0]}")
    if sys.version_info[:2] == (3, 9):
        print("host python is 3.9 -> local venv route")
        py = setup_local_venv()
    else:
        target = Path(args.target_dir).resolve() if args.target_dir else Path.cwd() / ".venv39"
        print(f"host python is not 3.9 -> need an isolated 3.9 interpreter")
        try:
            py = setup_uv(target)
            print(f"uv route OK -> {py}")
        except Exception as e:
            print(f"[uv route failed] {type(e).__name__}: {e}")
            try:
                py = setup_conda()
                print(f"conda route OK -> {py}")
            except Exception as e2:
                print(f"[conda route failed] {type(e2).__name__}: {e2}")
                print("\nNo Python 3.9 available. Install one of:")
                print("  - uv (recommended):  pip install uv")
                print("  - Miniconda, then:   conda create -n chords39 python=3.9 -y")
                sys.exit(2)

    try:
        install_all(py)
        run(py, "-W", "ignore", "-c",
            "import madmom, librosa, allin1_infer, demucs_infer, music21; "
            "from basic_pitch.inference import Model; print('analysis dependencies OK')",
            check=True)
    except subprocess.CalledProcessError as e:
        ap.exit(e.returncode, "Environment setup failed. See the dependency error above.\n")
    print("\nUse this interpreter (with -W ignore) for all scripts:")
    print(py)


if __name__ == "__main__":
    main()
