---
name: chords-analysis
description: Analyze harmony, key, progressions, sections, and modulations from recordings. Use for music analysis from audio or an existing score, score digitization into note events, or arranging audio into an editable five-piece band score.
license: MIT
---

# Chords Analysis Workflow

Pipeline for audio/score music analysis, cross-verified harmony review, and editable score export. Data contracts live in [references/schema.md](references/schema.md).

## Language & Delivery Rules

- Match the user's requested language (or the language of the user's message). Pass `--lang en` or `--lang zh-CN` to `scripts/run_all.py` and standalone renderers. For other languages, write the explanation in that language and pick `en` or `zh-CN` for generated files.
- Keep chord symbols (`Bb:maj/D`, `G:7`, `N`), filenames, and JSON field names verbatim.
- Always invoke the Python 3.9 analysis interpreter with `-W ignore` (silences madmom's `pkg_resources` warning).
- Point humans to `out/index.html` first; link engraved `*.sheet.html` and `*.pdf` companions when delivering scores.

## First-Time Environment Setup

- **Full repo (macOS Apple Silicon / Linux)**: install `uv` and `ffmpeg` (`brew install uv ffmpeg`, plus `xcode-select --install` if madmom fails to compile), then run `bash deploy.sh` and use `.venv39/bin/python`.
- **Full repo (Windows)**: `powershell -ExecutionPolicy Bypass -File deploy.ps1`, then use `.venv39\Scripts\python.exe`.
- **Standalone skill directory**: run `python3 scripts/setup_env.py` (`python` on Windows) and use the printed interpreter (`PY`).
- **Verify**: `<PY> -W ignore -c "import madmom, librosa; print('OK')"`.
- **Known madmom 0.16.1 constraints** (handled automatically by setup scripts): Python 3.9, `numpy<1.24`, `setuptools<81`, `cython` installed before `pip install --no-build-isolation madmom`. Do not silently switch engines on setup failure; report the full error.

## Entry Points by Input & Agent Capability

### 1. Audio Recording — Audio-Capable Model (Recommended When You Can Listen)

1. Listen to the recording first to identify the ensemble (solo piano, solo instrument, 4-stem band, or band with distinct guitar/piano).
2. Run `run_all.py` with `--audio-model` (or `CHORDS_AUDIO_MODEL=1`) and explicit routing:
   ```sh
   # Multi-instrument band
   <PY> -W ignore <skill-dir>/scripts/run_all.py audio/<file> --outdir out \
     --audio-model --transcription-profile detailed --lang zh-CN

   # Solo piano (uses mix + piano grand-staff layout + rhythm snap, skips YAMNet & stems)
   <PY> -W ignore <skill-dir>/scripts/run_all.py audio/<file> --outdir out \
     --audio-model --piano-solo --lang zh-CN
   ```
3. `--audio-model` automatically disables modules proven redundant or misleading when direct listening is available:
   - `instrumentation` (YAMNet routing — prone to `uncertain` fallback and 6-stem bleed hallucinations)
   - `materials` (`07_sections.py` contour clustering — `cross_verify.py --align-repeats` falls back to `struct.json` same-label segments)
   - `quality` (`01d_quality.py` offline chroma templates — re-enable via `--extended-harmony` or `--include quality`)
   - `summary` (`03_summarize.py` console text digest)
   - `score-analysis` (`score_workbench.py` on the *generated* `*.score.musicxml` — avoids circular analysis of generated accompaniment)
   - Keep `--harmony-review` (`review_auto.py`) off; audit disputed spans directly by listening + `cross_verify.py`.
4. **Keep core grounding layers enabled**: `01_extract`, `01b_structure`, `01c_voices`, `01e_transcribe`, `02_format`, `06_local_keys`, `04_map`, and `cross_verify.py`. Direct listening alone drifts on long-track BPM/timestamps, walking bass lines, and brief 1-semitone vocal pitches; combine ears with these layers.

### 2. Audio Recording — Text-Only Model

```sh
<PY> -W ignore <skill-dir>/scripts/run_all.py audio/<file> --outdir out --lang zh-CN
```

Runs all layers including YAMNet `instrumentation`, `07_sections.py`, `03_summarize.py`, and generated-score `score_workbench.py`. Use `--skip` for manual pruning (`instrumentation/stems/transcribe/rhythm-snap/transcription-score/quality/summary/map/keys/materials/score/score-analysis/pdf/review/player/bundle`).

### 3. Existing Score (MusicXML / MXL / MIDI / MSCZ / MSCX / Band Events / PDF)

```sh
<PY> -W ignore <skill-dir>/scripts/run_all.py score.musicxml --outdir out [--score-audio recording.wav] [--omr-bin /path/to/audiveris]
```

Read `*.score-analysis.json` for exact notes/parts in quarter-note units and `*.composition.json` for harmony, voice motion, motives, and texture. Use `scripts/score_workbench.py score.musicxml --audio recording.wav --serve` for measure-level listening and pitch edits (`--order`, `--anchors`, `--edits`).

### 4. Five-Piece Band Arrangement

Add `--prepare-band` to the audio `run_all.py` call to produce `*.band-evidence.json`, then follow [vendor/audio-to-band-score/SKILL.md](vendor/audio-to-band-score/SKILL.md) using `scripts/band_score.py`.

## Pipeline Layers (Actual Execution Order)

| Step | Script | Role & Degradation |
| --- | --- | --- |
| 0 (opt) | `instrumentation.py` | YAMNet ensemble detection & profile routing (`mix`/`standard`/`detailed`); skipped under `--audio-model` |
| 1 | `01_extract.py` | BTC-170 + madmom CNN+CRF ensemble (falls back to dual madmom). Retains per-engine votes, `root_agreement`, `triad_agreement`, `conflict_share`. Use `--list-engines` / `--engine a,b` |
| 2 | `01c_voices.py` | Demucs stems (`<outdir>/.stems/`) → pyin vocal melody + `bass.py` (Basic Pitch + octave folding + subharmonic repair + `chroma_agreement` self-check; pyin fallback only). Bass is sole evidence for slash inversions. Skipped for `mix` or `--skip stems` |
| 3 | `01b_structure.py` | `all-in-one-infer` beats, downbeats, BPM, meter (`meter_map`), and functional segments (falls back to madmom beats with no segment labels). Supports `--meter-map meters.json` |
| 4 (opt) | `01d_quality.py` | Offline chroma template quality refinement (`basic` 14 classes / `extended` 36 classes, upgrading only from 7th/6th bases). Skipped when BTC is active (unless `--extended-harmony`) or under `--audio-model` |
| 5 | `01e_transcribe.py` | Basic Pitch transcription on `mix`, `standard` (4 stems), or `detailed` (6 stems). Supports `--adtof-bin` / `ADTOF_BIN` (5-class drums) and `--reduce-accompaniment-bleed` |
| 6 | `02_format.py` | Merges layers into `<name>.chords.json` (`chords-v1`) + `<name>.lab`, respells chord labels for local keys, and preserves existing published manual chord timelines |
| 7 | `06_local_keys.py`, `07_sections.py` (opt), `04_map.py` | Local-key coverage gaps & tonicizations (`06`), contour-based material clustering (`07`, skipped under `--audio-model`), and combined Markdown report `<name>.analysis.md` (`04 --combined`) |
| 8 | `transcription_score.py`, `08_score.py` | Editable transcription draft (`*.transcribed.*`), lead sheet (`*.lead.*`), and three-part analysis score (`*.score.*` with **generated** harmony), plus `*.performance.mid`, `*.sheet.html`, `*.pdf`, optional `--transcription-mscz`. See [references/engraving.zh-CN.md](references/engraving.zh-CN.md) |
| 9 | `11_player.py`, `10_bundle.py` | Audio-following player (`*.player.html` with embedded review & chord editor) and unified `out/index.html` (`--track-dir` / `--review-dir` to combine folders) |

**Model weights**: manage via `scripts/models.py --status | --fetch-all | --check-updates` (`CHORDS_HF_MIRROR` / `HF_ENDPOINT` defaults to `https://hf-mirror.com`; set to `none` for official Hugging Face). Never let a weight download failure abort the whole pipeline; report which layer degraded and why.

## Verification, Editing & Evaluation Tools

- **Cross-verify disputed spans**:
  ```sh
  <PY> -W ignore <skill-dir>/scripts/cross_verify.py out/<name>.chords.json START END \
    [--pitches MIDI ...] [--voice-check] [--align-repeats] [--audio ORIGINAL_AUDIO]
  ```
  - `--pitches`: Hann-window original-mix dBFS probe (remember overtones/other instruments contribute energy).
  - `--voice-check`: flags stable vocal-stem pitches missing from or conflicting with transcription; also returns note-derived chord candidates and 4→3 suspension hypotheses.
  - `--align-repeats`: beat-chroma subsequence DTW across occurrences (queries excluded from fit); uses `.materials.json` when present or falls back to `struct.json` same-label segments.
  - Optional local BACHI symbolic chord estimates: `run_all.py --bachi-checkout PATH --bachi-checkpoint PATH [--bachi-python PY]` or standalone `scripts/bachi_evidence.py`.
- **Batch multimodal dispute slicer (for audio-capable models)**:
  ```sh
  <PY> -W ignore <skill-dir>/scripts/audio_review_pack.py out/<name>.chords.json \
    --outdir out/<name>.audio-review [--audio ORIGINAL_AUDIO] [--max-spans 10] [--align-repeats]
  ```
  Auto-selects diverse high-risk spans (suspicious `N` with notes, vocal residual discrepancies, engine conflicts, local-key departure breaks), slices short mix + aligned stem WAVs with context padding, and pairs them with `cross_verify` probes (including altered-dominant `7#5`/`7b5` symbolic candidates) in `review-pack.json` / `review-pack.md`.
- **Edit & publish chords, notes, or beat grids in place**:
  ```sh
  <PY> -W ignore <skill-dir>/scripts/timeline_edits.py out/<name>.chords.json --serve|--apply patch.json|--restore-previous
  <PY> -W ignore <skill-dir>/scripts/analysis_edits.py out/<name>.chords.json --apply-notes notes.json|--apply-meter meter.json|--restore-notes|--restore-meter
  ```
  Rebuilds downstream reports, LAB, scores, and player atomically while keeping `.chord-history/` / `.note-history/` / `.meter-history/` backups. Note edits on `bass`/`vocals` sync `voices.json` and recompute slash inversions; meter edits re-project bar/beat/meter while preserving published manual chord timelines.
- **Standalone harmony review bundle (optional, mainly for text-only workflows)**: `run_all.py AUDIO --harmony-review`, or `review_publish.py <name>.chords.json NEW_DIR --auto` + `review_server.py NEW_DIR`.
- **Standalone transcription / playback adjustments**: `transcription_score.py` supports `--piano-midi`, `--piano-layout`, `--performance-midi`, `--struct`, `--balance-stems`, `--track-gain bass=-7`, `--shape-cymbals`, `--hybrid-vocals`, `--no-rhythm-snap`, `--mscz`. Single-instrument release audit: `scripts/review_stem_releases.py`.
- **Artifact verification & run provenance**: `run_all.py` writes `<name>.run.json` (`pipeline-run-v1`), blocks downstream stages on critical upstream failures (`chords`/`format`) with exit code `2` (`--strict` exits `1` on degradations), and prevents stale same-name sidecar reuse. Check any output folder with `python scripts/pipeline_io.py verify out/<name>.chords.json [--audio recording.wav]`.
- **Evaluation**:
  - `05_eval.py out/<name>.chords.json ref.lab --vocab mirex [--boundary-tol 0.25] [--markdown report.md]` (preserves slash bass / inversions, reports boundary P/R/F1, 7-way error breakdown, and top error spans; supports `--manifest benchmark.json` for multi-clip split/style + optional beat evaluation; never quote self-consistency 1.000 as accuracy).
  - `12_eval_set.py pop909 --dir .cache/eval/pop909 --songs 001,002,003 --limit 90 --outdir out/eval --refine basic --fetch` (synthesized-audio regression baseline only).
  - `transcription_eval.py clips.json --output out/benchmark.json` (real-recording note/drum metrics tied to instrument, coverage, and onset tolerance).

## Analysis & Evidence Standards

- **Ground every claim in data and/or audited audio**: cite timestamps (`1:23.5 (83.5s) G:maj`) and note `confidence: "conflict"` intervals. Do not read raw full-track chord dumps for long songs; start from `*.analysis.md`, then zoom into target spans with `cross_verify.py` (and audio slices if audio-capable).
- **Per-section keys, never one global label**: `song.key` is only a duration-weighted summary. Establish each section's tonic, verify `key_source: stable`/`inherited` against `06_local_keys.py` coverage gaps, and report close `song.key_candidates` (relative/parallel ambiguity) openly.
- **Tonicization ≠ modulation**: brief `V/x → x` returning to the section tonic is a tonicization; sustained tonic shift into the next section is a modulation. Report direction and duration.
- **Structure labels ≠ melodic material**: verify whether repeated labels share melody/transposition (by listening or `07_sections.py`) before claiming a chorus or outro reuses material. Only call a section a pre-chorus if it is short, dominant-ending, and distinct.
- **Do not overclaim transcription or generated harmony**:
  - `*.score.musicxml` harmony is **generated from chord symbols**, not transcribed from audio.
  - `*.transcribed.musicxml` is a quantized pitched review draft; verify guitar/piano attribution, releases, and bleed against audio/stems.
  - Never invent slash inversions without bass stem/acoustic evidence; report `bass.chroma_agreement < 0.6` as unreliable.
  - When audio-capable, still cross-check brief (<200 ms) 1-semitone pitch disputes, dense altered voicings, and final cadences with `cross_verify.py` (`--voice-check` / `--pitches`) rather than relying solely on first-pass listening or unverified framework summaries.
- **Suggested report structure**: overview → key & modulations → per-section progressions (Roman numerals via `*.analysis.md`) → harmonic rhythm → cadences & highlights → low-confidence / unresolved list.
