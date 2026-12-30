# chords-analysis-skills

**English** · [简体中文](README.zh-CN.md)

Analyze chords, keys, form, beats, and multitrack note candidates from recordings, or review harmony and voice leading in an existing score. Packaged as a portable [Agent Skill](https://agentskills.io), it produces auditable structured evidence, bilingual reports, synchronized players, and editable scores. All Python scripts can also be run directly.

## Install the skill

```sh
git clone https://github.com/Costiae/chords-analysis-skills.git
cd chords-analysis-skills
```

Copy the entire `skills/chords-analysis/` directory into your agent's skills path:

| Agent | Project | Global |
| --- | --- | --- |
| OpenCode | `.opencode/skills/chords-analysis/` | `~/.config/opencode/skills/chords-analysis/` |
| Claude Code | `.claude/skills/chords-analysis/` | `~/.claude/skills/chords-analysis/` |

Other compatible agents can place the directory in their skill search path or read [SKILL.md](skills/chords-analysis/SKILL.md) directly.

## Set up and run

### First-time setup

From the repository root on **Apple Silicon macOS** or **Linux**:

```sh
# Apple Silicon macOS (native arm64 terminal)
brew install uv ffmpeg

bash deploy.sh
```

On **Windows** (PowerShell):

```powershell
powershell -ExecutionPolicy Bypass -File deploy.ps1
```

Deployment builds a Python 3.9 environment in `.venv39`, verifies imports, and fetches pinned weights declared in [models/manifest.json](skills/chords-analysis/models/manifest.json). Keep `.cache/python` while using `.venv39`, and ensure FFmpeg is on `PATH`. If you copied only `skills/chords-analysis/`, run `python3 scripts/setup_env.py` (`python` on Windows) from that directory and use the interpreter it prints.

### Run analysis

Inputs can be a single recording, a directory of recordings (WAV/MP3/FLAC/M4A/OGG/AIFF), or an existing score (MusicXML/MXL/MIDI/MSCZ/MSCX/band-events JSON; add `--omr-bin` for PDF or image scores). Open `out/index.html` when done.

**Audio-capable models (listen first to pick the ensemble route, then pass `--audio-model`):**

```sh
# Band recording (profile chosen directly by listening)
.venv39/bin/python -W ignore skills/chords-analysis/scripts/run_all.py \
  "audio/band.wav" --outdir out --audio-model --transcription-profile detailed --lang en

# Solo piano (skips YAMNet and separation while keeping piano grand-staff layout and rhythm snap)
.venv39/bin/python -W ignore skills/chords-analysis/scripts/run_all.py \
  "audio/piano.wav" --outdir out --audio-model --piano-solo --lang en
```

**Text-only models or standalone CLI runs:**

```sh
.venv39/bin/python -W ignore skills/chords-analysis/scripts/run_all.py \
  "audio/song.wav" --outdir out --lang en
```

Setting `CHORDS_AUDIO_MODEL=1` is equivalent to passing `--audio-model`.

## Pipeline layers (core vs optional)

`run_all.py` runs layer by layer with independent degradation. Use `--skip` to omit any module, or `--include` to re-enable optional modules selectively under `--audio-model`.

| Tier | Module / Script | Role | Default under `--audio-model` |
| --- | --- | --- | --- |
| Core | `01_extract.py` | BTC-170 + madmom chord ensemble with per-interval votes & conflict flags | Enabled |
| Core | `01b_structure.py` | all-in-one-infer beats, downbeats, BPM, meter, and functional segments | Enabled |
| Core | `01c_voices.py` | Demucs separation, vocal melody, and Basic Pitch bass candidates (skipped for `mix`) | Enabled (per profile) |
| Core | `01e_transcribe.py` | Basic Pitch original-mix / 4-stem / 6-stem transcription (optional ADTOF drums) | Enabled |
| Core | `02_format.py` | Merges layers into canonical `chords-v1` and `.lab` | Enabled |
| Core | `06_local_keys.py` | Sliding-window key coverage gaps and dominant tonicization / modulation audit | Enabled |
| Core | `04_map.py` | Measure chord grid, Roman numerals, recurring progressions, and `*.analysis.md` | Enabled |
| Core | `08_score.py` / `transcription_score.py` | Lead sheet, generated harmony analysis score, and transcription draft (MusicXML / MIDI / HTML / PDF) | Enabled |
| Core | `11_player.py` / `10_bundle.py` | Audio-following player, interactive staff sheets, and unified `index.html` | Enabled |
| Core verification | `cross_verify.py` | Original-audio frequency probes, `--voice-check`, and `--align-repeats` DTW alignment | On demand |
| Optional | `instrumentation` (`instrumentation.py`) | YAMNet instrument detection & auto routing (superseded by direct listening; avoids blind 6-stem bleed) | **Disabled** |
| Optional | `materials` (`07_sections.py`) | Melody-contour clustering (`cross_verify --align-repeats` falls back to same-label structure segments) | **Disabled** |
| Optional | `quality` (`01d_quality.py`) | Offline chroma template quality refinement (auto-skipped with BTC unless `--extended-harmony`) | **Disabled** |
| Optional | `summary` (`03_summarize.py`) | Console plain-text digest | **Disabled** |
| Optional | `score-analysis` (`score_workbench.py` on generated score) | Symbolic analysis of chord-generated `*.score.musicxml` (direct real score inputs still run it) | **Disabled** |
| Optional | `review_auto.py` (`--harmony-review`) | Heuristic whole-track harmony repair draft (audio models audit directly with listening + `cross_verify.py`) | **Disabled** |

## Key outputs

| File | Contents |
| --- | --- |
| `index.html` | Unified workspace: track switcher, timeline, sheet player, analysis, review, chord editor, and More outputs |
| `*.analysis.md` | Meter & modulation candidates, bar chord grid, Roman numerals, recurring progressions, local-key audit, and materials |
| `*.chords.json` / `*.lab` | Canonical [chords-v1](skills/chords-analysis/references/schema.md) data and MIREX time-aligned labels |
| `*.voices.json` / `*.instrumentation.json` | Separated melody & bass candidates; instrument-family routing report when enabled |
| `*.transcription.json` / `*.performance.mid` / `*.rhythm.struct.json` | Detected & filtered notes, recording-clock MIDI, and beat/rhythm alignment metadata |
| `*.player.html` / `*.sheet.html` | Recording-synced chord/note view and clickable engraved staff player |
| `*.lead.*` / `*.score.*` / `*.transcribed.*` | Lead sheet, generated-harmony review score, and editable transcription draft (MusicXML / MIDI / PDF) |
| `*.score-analysis.json` / `*.composition.json` / `*.score-review.html` | Score events, classical/jazz/modern harmony observations, and measure-level review |

## Common workflows

### 1. Cross-verify disputed spans

```sh
PY=.venv39/bin/python
SCRIPTS=skills/chords-analysis/scripts

"$PY" -W ignore "$SCRIPTS/cross_verify.py" "out/song.chords.json" 43.55 44.43 \
  --voice-check --align-repeats --pitches 59 60

# Batch multimodal review pack: auto-discover risky spans, slice short mix/stem WAVs + evidence
"$PY" -W ignore "$SCRIPTS/audio_review_pack.py" "out/song.chords.json" \
  --outdir out/song.audio-review --max-spans 10 --align-repeats
```

- Optional symbolic chord evidence via local [BACHI](https://github.com/AndyWeasley2004/BACHI_Chord_Recognition): pass `--bachi-checkout PATH --bachi-checkpoint PATH [--bachi-python PY]` to `run_all.py`, or run `bachi_evidence.py` on existing outputs.
- Standalone harmony review bundle: `review_publish.py out/song.chords.json out/review --auto`, served locally with `review_server.py out/review`.

### 2. Edit chords directly on the timeline

Open **Edit chords** in `*.player.html` to audition spans, move boundaries, split, merge, undo/redo, and save back into the analysis (previous versions are backed up in `.chord-history/`):

```sh
.venv39/bin/python skills/chords-analysis/scripts/timeline_edits.py \
  "out/song.chords.json" --serve --lang en
```

Use `--apply chord-timeline-edit.json` to apply an exported patch offline, or `--restore-previous` to roll back. Rerunning the same recording preserves published manual chord timelines.

To publish **note-level revisions** (updating `transcription.json`, `voices.json`, and bass slash inversions) or **downbeat/meter grid revisions** (re-projecting bar/beat positions while preserving manual chord timelines), use `analysis_edits.py` (with automatic `.note-history/` and `.meter-history/` backups):

```sh
"$PY" -W ignore "$SCRIPTS/analysis_edits.py" "out/song.chords.json" --apply-notes note-edits.json
"$PY" -W ignore "$SCRIPTS/analysis_edits.py" "out/song.chords.json" --apply-meter meter-edits.json
"$PY" -W ignore "$SCRIPTS/analysis_edits.py" "out/song.chords.json" --restore-notes   # or --restore-meter
```

### 3. Existing score analysis & audio alignment

```sh
"$PY" -W ignore "$SCRIPTS/run_all.py" score.musicxml --outdir out --lang en
"$PY" -W ignore "$SCRIPTS/score_workbench.py" score.musicxml --audio recording.wav \
  --outdir out --serve --lang en
```

Supports `--order` (performed repeats), `--anchors` (score-to-recording alignment), `--edits` (recompute after pitch revisions), and `--omr-bin` (Audiveris for PDF/image scores). See [engraving.zh-CN.md](skills/chords-analysis/references/engraving.zh-CN.md) for engraving and score-vs-MIDI verification checks.

### 4. Transcription tuning & five-piece band arrangement

- **Separation, drums & meter**: `run_all.py` supports `--transcription-profile mix|standard|detailed`, `--reduce-accompaniment-bleed`, `--balance-stems`, `--adtof-bin PATH` / `ADTOF_BIN`, `--meter-map meters.json`, and `--transcription-mscz`.
- **Standalone score re-export & playback calibration**: `transcription_score.py` supports `--performance-midi`, `--piano-midi`, `--piano-layout`, `--balance-stems`, `--track-gain bass=-7`, `--shape-cymbals`, `--hybrid-vocals`, `--no-rhythm-snap`, and `--mscz`; see `review_stem_releases.py --help` for single-instrument release audits.
- **Band arrangement**: pass `--prepare-band` to `run_all.py` to generate `*.band-evidence.json`, then follow [Audio to Band Score](skills/chords-analysis/vendor/audio-to-band-score/SKILL.md) with `band_score.py`.

### 5. Regression & transcription benchmarks

```sh
# POP909 synthesized-audio regression baseline
"$PY" -W ignore "$SCRIPTS/12_eval_set.py" pop909 --dir .cache/eval/pop909 \
  --songs 001,002,003 --limit 90 --outdir out/eval --refine basic --fetch

# Compare against reference .lab (preserves slash bass/inversions, boundary F1, error breakdown) or multi-clip manifest
"$PY" -W ignore "$SCRIPTS/05_eval.py" out/song.chords.json ref.lab --vocab mirex --markdown out/eval.md
"$PY" -W ignore "$SCRIPTS/05_eval.py" --manifest benchmark.json --out out/bench.eval.json --markdown out/bench.md

# Independent real-recording note/drum benchmark & output schema/SHA-256 verification
"$PY" -W ignore "$SCRIPTS/transcription_eval.py" clips.json --output out/benchmark.json
"$PY" -W ignore "$SCRIPTS/pipeline_io.py" verify out/song.chords.json --audio audio/song.wav

# Unit test suite
"$PY" -W ignore -m unittest discover -s skills/chords-analysis/scripts -p 'test_*.py'
```

Optional ADTOF / MT3-Infer evaluation runners use Python 3.12 with [requirements-transcription.txt](skills/chords-analysis/requirements-transcription.txt).

## Output language & model weights

- **Language**: `--lang en` or `--lang zh-CN` (default; alias `--language`, overrides `CHORDS_LANG`). Regenerate reports/index in another language without rerunning detectors via `04_map.py --combined` and `10_bundle.py`.
- **Weights**: `models.py --status` / `--fetch-all` / `--check-updates` manages pinned checkpoints in [manifest.json](skills/chords-analysis/models/manifest.json) (uses `hf-mirror.com` by default; set `CHORDS_HF_MIRROR=none` for Hugging Face directly; `deploy.sh --skip-weights` skips weight downloads). Demucs downloads on first separation.
- **References**: Agent workflow in [SKILL.md](skills/chords-analysis/SKILL.md), data contracts in [schema.md](skills/chords-analysis/references/schema.md), roadmap in [ROADMAP.md](ROADMAP.md), and verification design in [docs/harmonic-inference-and-verification.zh-CN.md](docs/harmonic-inference-and-verification.zh-CN.md).

[MIT License](LICENSE)
