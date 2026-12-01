# chords-analysis-skills

Portable agent skill for audio harmony analysis: **audio (mp3/wav/flac/m4a/ogg) →
chord recognition → structured JSON → LLM analysis / report / Q&A**.

Works with any agent harness that supports the [Agent Skills](https://agentskills.io)
convention (`SKILL.md` + supporting files), including OpenCode, Claude Code,
and other compatible runtimes.

## Install

### OpenCode

Clone into the project (or global `~/.config/opencode/skills`):

```sh
git clone https://github.com/Costiae/chords-analysis-skills.git
# per-project: copy/rename skills/chords-analysis into .opencode/skills/chords-analysis
# global:      copy into ~/.config/opencode/skills/chords-analysis
```

### Claude Code / other SKILL.md-compatible agents

Copy `skills/chords-analysis/` into the agent's skills directory
(e.g. `.claude/skills/chords-analysis` for Claude Code projects,
`~/.claude/skills/` globally).

### Any agent, manually

Point the agent at `skills/chords-analysis/SKILL.md` and let it follow the
workflow instructions. All steps are plain Python scripts — no harness-specific
features are required.

## Setup (once)

### One-command deployment (recommended)

```powershell
# Windows
powershell -ExecutionPolicy Bypass -File deploy.ps1
```

```sh
# macOS (Apple Silicon, native arm64 terminal)
brew install uv ffmpeg
# macOS / Linux, from the repository root
bash deploy.sh
.venv39/bin/python -W ignore skills/chords-analysis/scripts/run_all.py "audio/song.m4a" --outdir out
```

Deployment creates a Python 3.9 `.venv39` in the repository, installs the pinned
dependencies, checks that they import and prefetches the models listed in the manifest.
`run_all.py` reuses the deployment cache. On macOS and Linux,
`bash deploy.sh --skip-weights` installs dependencies only, and
`CHORDS_HF_MIRROR=none bash deploy.sh` uses the official Hugging Face endpoint.
Keep `.cache/python` on macOS and Linux while using `.venv39`. Model caches can be
regenerated. Demucs downloads its checkpoint on first use via its own cache.

On macOS, run `xcode-select --install` if the madmom build needs a compiler.
The Apple Silicon profile uses CPU for PyTorch and the ONNX version of Basic Pitch.
The pinned PyTorch release ships macOS wheels for Apple Silicon. Intel Macs
would need a separate PyTorch version and validation.

### Manual setup

```sh
cd skills/chords-analysis
python3 scripts/setup_env.py   # prints the interpreter to use (PY below)
```

On Windows, use `python` in place of `python3`.
The script auto-routes to Python 3.9: local `.venv` if already 3.9, otherwise `uv`,
otherwise conda. madmom 0.16.1 constraints are handled automatically
(`numpy<1.24`, `setuptools<81`, `cython` + `--no-build-isolation`).

All later commands: `PY -W ignore scripts/01_extract.py ...` (the `-W ignore`
suppresses madmom's pkg_resources deprecation warning).

**Verified in the wild** (Windows, Oct 2026): a 4:31 96 kHz FLAC ran the whole
pipeline — 304 large-vocabulary chords, 12 functional segments, melody/bass
stems, 6.7k transcribed notes, harmonic map with Roman numerals.

## Pipeline

```
audio/xxx.flac
  │  scripts/run_all.py         ← one-shot orchestrator (per-layer OK/SKIP report)
  │
  ├─ 01_extract.py             chords: BTC-170 + madmom-cnn ensemble (falls back to madmom×2)
  ├─ 01c_voices.py             aligned stereo Demucs stems → melody and bass evidence
  ├─ 01b_structure.py          segments, beats, downbeats, BPM, meter, tempo curve from shared stems
  ├─ 01d_quality.py            template quality refinement (skipped when BTC active)
  ├─ 01e_transcribe.py         Basic Pitch on original audio → MIDI + note events
  │  transcription_score.py   note events → editable MusicXML + printable and playable score
  ▼
out/xxx.struct.json / xxx.voices.json / xxx.quality.json / xxx.transcription.json
  │  scripts/02_format.py      fuse into chords-v1: bar/beat/section/bass per chord,
  │                            multi-evidence key, section-local keys, spelling, slash chords
  ▼
out/xxx.chords.json  ★ authoritative + xxx.lab (MIREX)
  │  scripts/03_summarize.py   timeline + harmonic rhythm
  │  scripts/04_map.py         combined analysis (bar grid, local keys, section materials)
  │  scripts/05_eval.py        mir_eval regression vs reference annotation
  │  scripts/12_eval_set.py    external dataset eval (POP909), regression baseline
  │  scripts/06_local_keys.py  section-key audit: coverage gaps + tonicization directions
  │  scripts/07_sections.py   section materials from melody contour + chords, label × material
  │  scripts/08_score.py      MusicXML + PDF (lead sheet + 3-part) + tempo-mapped MIDI
  │  scripts/11_player.py     audio-following score and expandable note/drum review
  │  scripts/10_bundle.py     out/index.html — one entry point linking every artifact
  ▼
out/index.html · xxx.analysis.md · xxx.player.html · xxx.{lead,score,transcribed}.{musicxml,pdf,sheet.html}
```

## What a complete analysis covers

| Layer | Source | Output |
|---|---|---|
| Chords | madmom ensemble (2 engines, cross-validated) | onset/offset + confidence |
| **Large-vocab chords** | **BTC-170 (BTC transformer, HF weights)** | **170 classes: maj7/min7/7/sus/dim/aug** |
| Bar grid | all-in-one beats and downbeat evidence | `bar` / `beat` per chord, `structure.meter_map` |
| Sections | all-in-one functional labels | intro/verse/chorus/bridge/outro |
| Tempo | all-in-one + beat-interval curve | BPM + meter + tempo curve |
| Melody | demucs vocals + pyin | notes, pitch-class profile, phrase endings |
| Bass / inversions | demucs bass + Basic Pitch (event-based) → octave fold → monophonize → sub-harmonic repair | slash chords (`C:maj/E`), `bass_share` gate |
| Chord quality | BTC-170 → template fallback (basic/extended) | maj7/min7/7/sus/dim/aug + 9/11/13/altered |
| **Transcription** | **Basic Pitch per demucs stem** | **note events + MIDI per stem** |
| Key / mode | chords + melody + phrase anchors + **section-scoped** key, coverage-checked | per-section tonic, gaps where it fails |
| Tonicization | `06_local_keys.py` (dominant → target resolutions) | direction (V/vi, V/III…), duration |
| Section material | `07_sections.py` (transposition-invariant melody contour + chords) | material IDs, label × material matrix, pre-chorus |
| **Score** | **`08_score.py` (downbeat grid + tempo curve + music21)** | **`.lead.musicxml`, `.score.musicxml`, tempo-mapped `.score.mid`** |
| **Human review** | **`09_review.py` (SVG)** | **Expandable overview in `.player.html` alongside audio playback** |
| **Player** | **`11_player.py` (dots on staves + `<audio>`)** | **`.player.html`: original audio, per-section key signature, score follows, current note/chord highlighted** |
| Modulations | per-section key estimates and local key audit | `song.key_changes` with times, evidence, and direction |
| Progressions | n-gram mining | repeated progressions with Roman numerals |
| Evaluation | mir_eval (05_eval.py self-check; **12_eval_set.py external**) | root/majmin/triad/sevenths/mirex |

## Evaluation

`05_eval.py` is **self-consistency only** (it scores the pipeline against the
`.lab` it just wrote; 1.0000 means "the plumbing works", not accuracy).

`12_eval_set.py` adds an external regression baseline on **POP909** (MIT, pop
songs with MIDI + chord annotations): it synthesizes audio from the MIDI, runs
the real extraction chain and scores with mir_eval. Three songs × 90 s, madmom
ensemble:

| quality refinement | root | majmin | mirex | sevenths |
|---|---|---|---|---|
| none | 0.919 | 0.920 | 0.886 | 0.880 |
| basic (14 classes) | 0.919 | 0.920 | **0.907** | 0.877 |
| extended (36 classes) | 0.919 | 0.920 | **0.907** | 0.871 |

Audio is synthesized, so these are **relative** numbers: compare the same table
before and after a change. The harness also caught a design mistake — letting
triads jump straight to `add9`/`6/9` dropped mirex to 0.888, so extended upgrades
are now restricted to 7th/6th bases.

```sh
PY scripts/12_eval_set.py pop909 --dir .cache/eval/pop909 --songs 001,002,003 \
   --limit 90 --outdir out/eval --refine basic --fetch
```

## What the score is, and what it is not

The export is a **review score**: it is built from the analysis, not from a
dedicated score model, and it says so in the part names.

- Melody and bass use a sixteenth-note grid with eighth-note triplets where both
  internal thirds of a beat have onset evidence. The score retains its tempo map.
- The melody is single-voice, folded into C3–C6 and octave-corrected; corrected
  notes are red in the player’s review overview.
- The `Harmony (generated from symbols)` staff is **generated from chord symbols**,
  not transcribed from audio. It exists so the score is playable, not as evidence.
- Not transcribed: drums, piano/guitar voicing (which notes, which position),
  performance techniques, lyrics. Tab export is therefore not meaningful yet.

Remaining gaps include reliable instrument attribution in dense mixes, dense
polyphonic transcription, and **no real-recording ground truth**. The POP909
harness uses synthesized audio, so it validates the chain and relative changes,
not absolute accuracy on commercial recordings.

## Reviewing instrument candidates

```sh
.venv39/bin/python -W ignore skills/chords-analysis/scripts/run_all.py \
  "audio/song.wav" --outdir out
```

The default `auto` profile first runs local YAMNet instrumentation analysis
across the recording. Review `*.instrumentation.json` for the window-level
evidence and chosen route. Strong solo candidates keep the original track.
Mixed recordings route to four sources, with six-source separation selected
when there is guitar or piano evidence. Uncertain active recordings keep
the wider set of candidates. The default installation fetches the pinned
YAMNet archive through the shared model manifest. If the model is unavailable,
the report records the fallback to the original track.

Override routing with `--transcription-profile mix`, `standard`, or `detailed`.
`--skip stems` keeps the original track for transcription. The beat model may
still use separation internally for timing features. `detailed` adds
`htdemucs_6s` on the same timeline. It uses
its guitar, piano, and residual accompaniment stems as additional listening
evidence. The six-source model downloads on first use. Each separation manifest
records the original file hash, model, sample count, and stem paths.

Review `*.transcription.json` and its per-track MIDI together. `candidates`
preserves model detections for inspection. `notes` contains the processed note
events used for MIDI. Every separation label is a model estimate. Check them
against the stems and mix, especially where instruments bleed between tracks.
Open the MusicXML review score for melody, bass, and generated harmony.

## Editable transcription draft

Open any five-line score from `index.html`. Click a measure to seek, then switch
between the original recording and that score's MIDI at the same musical position.
Playback follows the measure and highlights sounding notes. The lead-sheet MIDI
plays the engraved melody. The transcription MIDI plays the quantized notes as
engraved. Each score also has a printable PDF and
editable MusicXML. Use `--skip pdf` with `run_all.py` to omit PDF exports.

The transcription player also offers performance MIDI on the recording's time
axis. The pipeline refines this MIDI before deriving the transcription score and
lead melody. For a single mix or piano track, rhythm snapping compares detected
notes with acoustic attacks and locally measured quarter beats. A repeating
late offbeat can use the last triplet subdivision. Nearby straight slots remain
available, and the source onset can move by at most 30 ms. A carried release is
shortened when a new chord and grouped endings near a pedal release support
clearing a stack of carried seconds. The rule looks for three pitches linked by
semitone or whole-tone intervals in the same staff and selects supported releases
with the fewest additional changes it can find.

The `.rhythm.struct.json` file contains the shared beat grid and a per-note audit
on the recording's time axis. The one-shot pipeline supplies it to both score
exports. Reuse it as `--struct` alongside a generated `--performance-midi` in a
standalone export. Use `--skip rhythm-snap` in `run_all.py` or
`--no-rhythm-snap` in `transcription_score.py` to reproduce detector timing.
The rhythm review compares audible upper-line motifs across the recording,
including transposed repeats. Two matching occurrences can confirm a triplet
slot when the surrounding attacks support it independently in both passages.
The `motif_recurrence` audit records how many corresponding attacks were found,
their timing disagreements before and after refinement, and possible pitch
and release differences. To apply motif review to an existing
`--performance-midi`, add `--review-motifs`.
For piano MIDI with sustain events, add `--release-reference SECOND.transcription.json`
to refine releases using an independent transcription of the same recording.
The reference release has to land at a corroborating acoustic attack on the
shared grid, during the pedal hold. This also allows a supported cut between
beats where an old note creates a stack of seconds. The edited MIDI retains the
original attacks and control events. Its `.rhythm.struct.json` records the release edits.
With `--review-motifs`, the release pass also checks matching phrases for
notes held to pedal-up. A shorter release needs a matching boundary in the peer
MIDI and matching estimates for both occurrences from a reference. Repeat
`--release-reference` to supply more transcriptions of the same recording.

Both scores include the detected chord symbols, section labels, and key candidates.
To use manual MIDI corrections, pass `--performance-midi FILE.mid` to
`transcription_score.py` and `08_score.py`. Keep the reviewed file on the original
MIDI timeline so its performance times still align with the recording.

To render an existing score, use `scripts/score_sheet.py FILE.musicxml` with an
optional `--midi` and aligned `--audio`. `--audio-start` sets the first barline's
time in the recording when it starts after an introduction or pickup.
For layout-only work, pass the existing notation MIDI with `--midi`. The renderer
checks the pitch, onset, and release of every note against it before writing the
HTML and PDF. Use `--midi-start-q` for MIDI-only pickup padding, for example `5/3`.

Audio analysis also writes `<name>.transcribed.musicxml` from the processed note
events. Open it in MuseScore to edit the draft. It preserves overlapping durations as separate
voices, and ties notes across barlines. It uses a sixteenth-note grid with detected
eighth-note triplets and any
available matching `*.struct.json` for tempo and meter. Without detected barlines
it uses a regular grid. The fallback is 120 BPM in 4/4 when timing data is absent.
Drums and pitch bends stay outside this pitched-note draft.

```sh
PY=.venv39/bin/python
SCRIPTS=skills/chords-analysis/scripts
"$PY" "$SCRIPTS/run_all.py" "audio/song.wav" --outdir out --transcription-profile detailed --transcription-mscz
"$PY" "$SCRIPTS/transcription_score.py" "out/song.transcription.json" --mscz
"$PY" "$SCRIPTS/transcription_score.py" "out/song.piano.mid" --piano-midi
```

The flags above also write `<name>.transcribed.mscz` using an installed MuseScore
Studio. The first command runs audio analysis. The second reuses an existing
transcription and can use its source recording for rhythm snapping. The standalone command accepts
`--struct`, `--bpm`, and `--meter` to supply timing data for older transcriptions.
For a checked pickup, add `pickup` to the structure JSON. Its `start` is in
recording seconds, `quarter_length` gives the notated length as a number or a
fraction such as `"4/3"`, and optional `beats` lists the intervening quarter
beats in recording seconds. The first entry in `downbeats` starts measure 1.
Use `reviewed_triplet_beats` to list verified quarter-beat start times in
recording seconds when a repeated long-short figure supports a late triplet offbeat.
`--piano-midi` engraves an existing single-piano MIDI on staves chosen by pitch
and leaves the performance MIDI available for playback with its pedal events.
The grand staff marks damper changes below the bass staff when the source piano
MIDI has CC64. The SMuFL pedal sign sits to the left of each opening hook, and brief lifts appear
as retakes in a continuous bracket. MusicXML
playback and the notation MIDI both use the recorded pedal times and values.
Use `--piano-layout` with a single-track piano transcription JSON to get the
same grand staff while retaining the recording's chord symbols and playback alignment.
Both piano layouts assign middle C and above to the right hand and lower pitches
to the left hand. Each staff uses one voice, with individual ties in overlapping chords.
Add `--connect-upper-attacks` with `--piano-layout` for an attack-based reading.
Each group of right-hand notes releases at the next right-hand attack in the
source MIDI. Pedal changes continue to control the resonance. The shared
`.rhythm.struct.json` records these key releases and enables the lead sheet to
choose the highest note present at each right-hand attack.
Export refreshes the generated MusicXML. Save edits to a separate file or to
the MSCZ project. To replace an existing MSCZ deliberately, add
`--mscz --overwrite-project` to the standalone command.

## Meter and key changes

The harmony map lists meter changes and modulation candidates on the recording
timeline. The automatic meter pass compares 3/4 and 4/4 runs using the model's
downbeat activations and keeps the fixed-meter decode when switch evidence is
weak. A report may also flag isolated bars for review. The section key timeline
records the old key, the new candidate, and the interval supporting that
candidate. The local key report separately lists coverage gaps and
tonicizations.

For other meters or corrected barlines, supply `--meter-map meters.json` to
`run_all.py` or `01b_structure.py` with one audio file. Example format:

```json
{
  "changes": [
    {"bar": 1, "numerator": 3, "denominator": 4},
    {"bar": 17, "numerator": 6, "denominator": 8}
  ]
}
```

Bar 1 is the first downbeat, and changes must be in increasing bar order.
An optional `downbeats` array of increasing times in seconds replaces the
detected barlines when they need correction. Provide the start times of each
measure and, when available, the ending barline. Mixed meters carry through
to the analysis score MIDI and both MusicXML exports. When the tracked quarter
beats agree with the barlines and meter, the score grid uses those beats for
alignment. The score MIDI and MusicXML use steady tempos between sustained
tempo changes. The player follows the measured beat grid in original-recording
mode. The raw note MIDI keeps the original event times.

## Band arrangement and score analysis

The bundled [Audio to Band Score workflow](skills/chords-analysis/vendor/audio-to-band-score/SKILL.md)
covers five-piece arranging, difficulty and tuning choices, TAB, playability
repair, evidence audits, and MSCZ/PDF/MIDI export. Ask the skill to arrange an
audio file for the band, or use the CLI for an existing event file.

```sh
PY=.venv39/bin/python
SCRIPTS=skills/chords-analysis/scripts
"$PY" "$SCRIPTS/run_all.py" "audio/song.wav" --outdir out --prepare-band
"$PY" "$SCRIPTS/band_score.py" --help
"$PY" "$SCRIPTS/band_score.py" build --events work/events.json \
  --output work/band.musicxml --report work/playability.json
"$PY" "$SCRIPTS/band_score.py" export --score work/band.musicxml \
  --events work/events.json --playability-report work/playability.json \
  --rhythm-evidence work/rhythm-evidence.json --fidelity-evidence work/fidelity-evidence.json \
  --out-dir work/export --name song_band
"$PY" "$SCRIPTS/run_all.py" work/events.json --outdir out
```

`--prepare-band` collects the existing harmony, rhythm and separated candidates
into `*.band-evidence.json`. For the upstream fine-tuned four-source plus
six-source comparison and its standalone evidence scripts, run `band_score.py
separate --profile high`. Authored `events.json`, independent rhythm evidence,
and independent pitch evidence feed the documented review and export steps.
Install MuseScore Studio for native conversion. Its standard Apple Silicon app
installation is detected automatically. `MUSESCORE_BIN` selects another executable.

Use the same `run_all.py` entry point to read compact band events, MusicXML, MXL,
MIDI, MSCZ, or MSCX. `*.score-analysis.json` records exact rational quarter-note
positions and durations, notes and rests by part and measure, tempo/meter/key
markers, and per-part pitch and onset summaries. This export is also produced
for the standard audio-analysis score.

## Composition analysis and listening review

```sh
PY=.venv39/bin/python
SCRIPTS=skills/chords-analysis/scripts
"$PY" "$SCRIPTS/score_workbench.py" score.musicxml --audio recording.wav --outdir out --serve
```

Open the loopback URL printed by the command. Select a measure to loop audio,
adjust its starting anchor, or edit a pitch and recompute the observations.
The page exports revisions as `score-edits-v1` JSON. Apply them to the original
score with `--edits`. Supply `--order order.json` with an array such as
`[1, 2, 1, 2, 3]` for the recorded repeat order. `--anchors anchors.json`
accepts objects such as `{"q":"8","seconds":4.2}` on the performed timeline.
Alignment uses chroma and attack features, and starts as a review draft.

`*.composition.json` contains classical Roman numerals and cadence candidates,
jazz progressions, extensions and guide-tone targets, plus modern pitch-class
sets, interval vectors, quartal stacks, clusters, parallel voicings and pedals.
It also records voice motion, repeated interval/rhythm patterns and per-measure
texture. The review includes note-based hypotheses alongside authored chord
symbols. Printed PDFs and images can be supplied with `--omr-bin /path/to/audiveris`.

## Benchmarking transcription on annotated recordings

```sh
uv venv --python 3.12 .cache/model-env
uv pip install --python .cache/model-env/bin/python \
  -r skills/chords-analysis/requirements-transcription.txt
"$PY" "$SCRIPTS/transcription_eval.py" clips.json --output out/benchmark.json \
  --adtof-bin .cache/model-env/bin/adtof --mt3-bin .cache/model-env/bin/mt3-infer
```

Both model arguments are optional. The pinned [ADTOF PyTorch](https://github.com/xavriley/ADTOF-pytorch)
and [MT3-Infer](https://github.com/openmirlab/mt3-infer) dependencies use a separate Python
3.12 environment. MT3-Infer's automatic YourMT3 download uses Git LFS, and it can
also read a checkpoint already present under `MT3_CHECKPOINT_DIR`.
To compare existing outputs, use a manifest such as:

```json
{"schema":"transcription-benchmark-v1","clips":[{
  "id":"clip-01","audio":"clip.wav","drum_audio":"aligned-drums.wav",
  "annotation_source":"Independent note and drum annotation",
  "reference":"reference.json",
  "predictions":{"baseline":"song.transcription.json"},
  "drum_map":{"35":36,"46":42}
}]}
```

Paths are relative to the manifest. Notes in JSON contain `start`, `end`, `midi`
and `stem` (or `instrument`). MIDI inputs use the percussion flag and General
MIDI programs, with optional `reference_roles` and per-model `prediction_roles`
for overrides. `prediction_scope` restricts a model to annotated roles. Reports
include per-instrument onset/offset scores, per-drum-class scores, candidate
octave errors, clip coverage, and runtime when the evaluator runs a model.
For a real drum benchmark, [MDB Drums++](https://github.com/xavriley/MDBDrumsPlusPlus)
provides recordings with separate MIDI annotations. Map any instrument aliases
to a shared drum class in the manifest to compare models with different kits.

## Next: multi-instrument transcription (separate environment)

The current stack is pinned to Python 3.9 because of madmom. The strongest
open multi-instrument option, **YourMT3+** (MT3 family, 8-stem separation,
~536 MB weights, CPU-capable), requires **Python ≥ 3.10** — so it cannot live in
`.venv39`. `openmirlab/mt3-infer` wraps YourMT3/MR-MT3/MT3-PyTorch behind one
`transcribe()` API. The intended path is a second environment (`.venv311`) used
only for transcription, writing the same `transcription.json` shape, so the rest
of the pipeline (score, review page, analysis) is unchanged.

That is what would move the score from "review-grade" to "piano/drum parts
usable"; it does not remove the need for human annotation.

## Reproducibility

- Weights are pinned: BTC to a **commit sha**, harmonix artifacts to **sha256**;
  `models.py` verifies every download and never silently upgrades.
- `--check-updates` reports remote changes without applying them — upgrades are
  an explicit decision, then re-run `05_eval.py` against a reference `.lab` to
  confirm the change is actually an improvement.
- Degradation order is fixed and reported: BTC-170 → madmom ensemble → template
  quality → maj/min; structure → beat-only; melody → bass-only; bass →
  Basic Pitch → pyin; transcription → skipped.

## Model fetching

All remote weights are declared in `skills/chords-analysis/models/manifest.json`
and fetched by `scripts/models.py` (mirror-aware, sha256-verified, resumable,
`--check-updates` HEAD comparison). Mirror defaults to `https://hf-mirror.com`;
override with `CHORDS_HF_MIRROR`.

```sh
PY scripts/models.py --status        # cached artifacts
PY scripts/models.py --fetch-all     # download + verify
PY scripts/models.py --check-updates # detect remote updates without downloading
```

If a fetch fails nothing breaks: structure falls back to beat tracking, melody to
bass-only, large-vocab to template quality refinement, and finally to raw
maj/min chords — the pipeline always reports which layer degraded.

## The chords-v1 format

See [`skills/chords-analysis/references/schema.md`](skills/chords-analysis/references/schema.md).
Snapshot:

```json
{
  "schema": "chords-v1",
  "song": { "title": "...", "source_file": "audio/xxx.flac", "duration_sec": 213.4,
            "engine": "madmom-dcchord", "key": "C major (inferred, heuristic)" },
  "chords": [
    { "start": 1.6, "end": 2.5, "label": "F:maj", "bar": 1, "beat": 1 }
  ],
  "stats": { "total_chords": 87, "unique_labels": ["C:maj", "G:maj"],
             "chord_histogram": { "C:maj": 21.0, "G:maj": 18.0 } }
}
```

Labels follow the MIREX chord format (`root:quality` — maj, min, maj7, min7, 7,
dim, aug, sus2, sus4, hdim7, `N` for no-chord).

## Pluggable engines

Chord recognition is **accuracy-first and engine-agnostic**. No engine is 100%
accurate, so:

- Two independent engines run by default (ensemble) and cross-validate each other;
  disagreement intervals are flagged `confidence: "conflict"` in the JSON.
- All engines are registered in `skills/chords-analysis/scripts/engines.py`.
  Adding a future/better model (ChordFormer, BTC, a commercial API…) means writing
  one `detect(audio) -> [{"start","end","label"}]` function and one registration
  line — the rest of the pipeline never changes. `--engine a,b,c` ensembles any
  combination; `--list-engines` shows what's available.

Interpretation of `ensemble.agreement`: ≥0.85 trustworthy · 0.65–0.85 hedge your
wording · <0.65 suggest manual review (common for jazz / dense electronic /
percussion-only material).

## License

MIT
