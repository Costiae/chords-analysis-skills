#!/usr/bin/env bash
# One-shot reproducible deployment for the chords-analysis skill (macOS / Linux).
#
# Creates a self-contained Python 3.9 environment next to this script:
#   .venv39/            Python 3.9 + all packages
#   .cache/{uv,python,torch,huggingface,models}
#
# No conda required. Keep .cache/python while using the managed venv.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_DIR="$ROOT/skills/chords-analysis"
VENV="$ROOT/.venv39"
PY="$VENV/bin/python"
CACHE="$ROOT/.cache"
MIRROR="${CHORDS_HF_MIRROR:-https://hf-mirror.com}"

case "${1:-}" in
  "") ;;
  --skip-weights) ;;
  -h|--help) echo "Usage: bash deploy.sh [--skip-weights]"; exit 0 ;;
  *) echo "Usage: bash deploy.sh [--skip-weights]" >&2; exit 2 ;;
esac
if [ "$#" -gt 1 ]; then
  echo "Usage: bash deploy.sh [--skip-weights]" >&2
  exit 2
fi

if [ "$(uname -s)" = Darwin ]; then
  if [ "$(uname -m)" != arm64 ]; then
    echo "macOS deployment needs arm64 Python and PyTorch. On Apple Silicon, run this in a native terminal." >&2
    exit 1
  fi
  if ! command -v uv >/dev/null || ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then
    echo "Install uv and FFmpeg and make them available on PATH: brew install uv ffmpeg" >&2
    exit 1
  fi
fi

echo "== chords-analysis deploy =="
echo "root   : $ROOT"
echo "python : $PY"
echo "cache  : $CACHE"

mkdir -p "$CACHE"
export UV_CACHE_DIR="${UV_CACHE_DIR:-$CACHE/uv}"
export UV_PYTHON_INSTALL_DIR="${UV_PYTHON_INSTALL_DIR:-$CACHE/python}"
export TORCH_HOME="$CACHE/torch"
export HF_HOME="$CACHE/huggingface"
export CHORDS_MODEL_DIR="$CACHE/models"
export CHORDS_HF_MIRROR="$MIRROR"
export MPLCONFIGDIR="${MPLCONFIGDIR:-$CACHE/matplotlib}"
if [ "$MIRROR" = "none" ]; then
  export HF_ENDPOINT=https://huggingface.co
else
  export HF_ENDPOINT="$MIRROR"
fi

echo "[1/6] ensuring uv ..."
if ! command -v uv >/dev/null 2>&1; then
  python3 -m pip install --quiet --user uv || {
    echo "uv install failed; install it manually: https://docs.astral.sh/uv/"; exit 1; }
  export PATH="$HOME/.local/bin:$PATH"
fi

echo "[2/6] ensuring Python 3.9 ..."
uv python install --no-bin 3.9

echo "[3/6] venv ..."
[ -x "$PY" ] || uv venv --managed-python --python 3.9 --seed "$VENV"
"$PY" -c '
import platform
import sys

native = sys.platform != "darwin" or platform.machine() == "arm64"
sys.exit(sys.version_info[:2] != (3, 9) or not native)
' || {
  echo "Expected native Python 3.9 in $VENV. Move that environment aside and retry." >&2
  exit 1
}

echo "[4/6] packages ..."
uv pip install --python "$PY" "setuptools<81" wheel cython "numpy<1.24"
uv pip install --python "$PY" --no-build-isolation "madmom==0.16.1" || {
  echo "madmom build failed. On macOS, install the build tools with xcode-select --install and retry." >&2
  exit 1
}
uv pip install --python "$PY" -r "$SKILL_DIR/requirements.txt"

echo "[5/6] dependency smoke test ..."
"$PY" -W ignore -c '
import madmom, librosa, soundfile, torch, transformers, mir_eval, music21
import allin1_infer, demucs_infer
from basic_pitch.inference import Model

print("analysis dependencies OK")
'

if [ "${1:-}" = "--skip-weights" ]; then
  echo "[6/6] model weights skipped (--skip-weights)"
else
  echo "[6/6] model weights (mirror: $MIRROR) ..."
  "$PY" -W ignore "$SKILL_DIR/scripts/models.py" --fetch-all
fi

cat <<EOF

Done. Use this interpreter:
  $PY

One-shot analysis:
  "$PY" -W ignore "$SKILL_DIR/scripts/run_all.py" "audio/song.wav" --outdir out

run_all.py reuses the repo cache. For standalone scripts, export:
  export TORCH_HOME="$CACHE/torch"
  export HF_HOME="$CACHE/huggingface"
  export CHORDS_MODEL_DIR="$CACHE/models"
EOF
