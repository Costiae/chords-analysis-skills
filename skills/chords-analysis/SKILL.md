---
name: chords-analysis
description: Analyze harmony, key, progressions, sections, and modulations from recordings. Use for music analysis from audio or an existing score, score digitization into note events, or arranging audio into an editable five-piece band score.
license: MIT
---

# Chords Analysis Workflow

A complete pipeline: audio → chord recognition → formatted JSON → LLM analysis / report / Q&A.
The standard data format is documented in `references/schema.md`.

Use the language requested by the user for analysis, explanations, and reports.
When no language is specified, follow the user's message. Pass `--lang en` or
`--lang zh-CN` to `scripts/run_all.py` to match the generated Markdown and HTML
to the requested language. Use the same option for individual report and page
renderers. For other languages, write the user-facing analysis
in that language and use either supported language for generated artifacts.
Keep chord symbols, filenames, and JSON field names as written in the artifacts.

- For a MusicXML, MIDI, MuseScore, or compact band events file, give that
  file to `scripts/run_all.py`. Read the resulting `*.score-analysis.json` for
  individual notes, parts, and exact times in quarter-note units.
- Read `*.composition.json` for classical, jazz, and modern harmony observations,
  voice motion, recurring motives, and texture. Use `scripts/score_workbench.py`
  with `--audio` and `--serve` for measure-level listening and pitch corrections.
  Cadences, guide-tone resolutions, and voicing labels are hypotheses to check
  against the score and performance. Cite their measure and supporting notes.
- To compare transcription quality, use `scripts/transcription_eval.py` with
  independent note annotations and matching clips. Keep real-recording metrics
  tied to their instrument, coverage, and onset tolerance.
- For an editable draft of transcribed parts, open `*.transcribed.musicxml`
  from the audio run. Add `--transcription-mscz` for a MuseScore project.
  For existing results, run `scripts/transcription_score.py <name>.transcription.json`
  with optional `--mscz`. The draft quantizes pitched notes and keeps overlapping
  durations. Check track attribution and rhythm against the recording.
- For a five-piece band arrangement, add `--prepare-band` to the audio run to
  collect the candidate evidence, then follow the bundled [Audio to Band Score
  workflow](vendor/audio-to-band-score/SKILL.md). `scripts/band_score.py` exposes
  the bundled separation, event compilation, playability and evidence audits,
  repair, and MuseScore export commands. Keep checked musical observations
  alongside the editable event file.

## Directory conventions

- Audio files: `audio/`; all outputs: `out/` (created as needed relative to the
  agent's working directory — adjust to the user's project layout as appropriate)
- Authoritative data file: `out/<name>.chords.json` (chords-v1 schema)
- Scripts (paths relative to this skill's base directory): `scripts/01_extract.py`
  (recognition), `scripts/02_format.py` (normalization), `scripts/03_summarize.py` (summary)
- Engines are pluggable via `scripts/engines.py`; adding a better model in the future
  is one function + one registration line. Run `01_extract.py --list-engines` to
  see what's available.

## First-time environment setup

On Apple Silicon, use a native arm64 terminal and install `uv` and FFmpeg
(`brew install uv ffmpeg`). If madmom fails to compile, install the Xcode
Command Line Tools with `xcode-select --install` and retry. If you have the full
repository, prefer `bash deploy.sh` from its root and use `.venv39/bin/python`.
The pinned PyTorch dependency on macOS requires Apple Silicon.

For a standalone skill, run from its base directory (`python` on Windows):

```
python3 scripts/setup_env.py
```

The script probes your host and picks the first route that works:
- host Python is 3.9 → creates `.venv` in the skill directory
- otherwise, `uv` available → `uv python install 3.9` + `uv venv --python 3.9`
  (recommended; no admin rights, no conda required)
- otherwise, `conda` available → conda env `chords39` (Python 3.9)
- otherwise it stops and tells you what to install

It prints the interpreter (`PY`) to use for every later step. madmom 0.16.1 walls
hit in real testing: needs Python ≤3.9 (`collections.MutableSequence`),
`numpy<1.24` (`np.float`), `setuptools<81` (`pkg_resources`), and a
`--no-build-isolation` build with `cython` pre-installed.

madmom 0.16.1 install recipe (handled automatically, recorded for debugging):
`setuptools<81` (pkg_resources) + `cython` + `numpy<1.24` pre-installed, then
`pip install --no-build-isolation madmom`, then `librosa`.
Verified combo (Windows, Oct 2026): Python 3.9 / numpy 1.23.5 / madmom 0.16.1 / librosa 0.11.

**Always invoke the analysis python with `-W ignore`** — madmom emits a
pkg_resources deprecation warning on import that pollutes stderr.

Verify afterwards:

```
<PY> -W ignore -c "import madmom, librosa; print('OK')"
```

If setup fails, report the error to the user; do not silently switch engines.

## Workflow steps

0. **One-shot alternative**: `<PY> -W ignore <skill-dir>/scripts/run_all.py audio/<file> --outdir out` analyzes
   the recording and prints a per-layer OK/SKIP summary. Transcription defaults to the original audio.
1. **Locate input**: find the audio the user refers to (default scan `audio/` for
   mp3/wav/flac/m4a/ogg/aiff).
2. **Extract chords** (accuracy-first: ensemble cross-validation by default):
   ```
   <PY> -W ignore <skill-dir>/scripts/01_extract.py audio/<file> --outdir out
   ```
   BTC and madmom CNN+CRF run when BTC weights are available, with two madmom
   engines as the fallback. Root and triad agreement are reported separately.
   The downstream JSON retains individual votes, `confidence: "conflict"` and
   `conflict_share` for chords overlapping a disputed interval. Triad agreement
   leaves sevenths and extensions open. `--list-engines` shows available engines;
   `--engine a,b,c` runs any
   combination; if the primary engine fails, the next one is used automatically.
   Relay any failure output to the user in full.
2b. **Structure analysis** (segments / beats / BPM — do NOT guess sections from
   chords; run the dedicated model):
   ```
   <PY> -W ignore <skill-dir>/scripts/01b_structure.py audio/<file> --outdir out
   ```
   Uses all-in-one-infer
   (functional segments: intro/verse/chorus/bridge/outro +
   beats + downbeats + BPM + meter). If unavailable, falls back to madmom beat
   tracking (no segment labels — then say so instead of guessing). Weights are
   fetched from HuggingFace; on blocked networks use `HF_ENDPOINT=https://hf-mirror.com`
   and pre-place the `harmonix-fold*.pth` files in `~/.cache/torch/hub/checkpoints`.
2c. **Optional melody and bass candidates** (mode/key evidence and inversions):
   Check the arrangement against the original recording and available credits before
   opting into separation. The model's output labels are candidates for review.
   ```
   <PY> -W ignore <skill-dir>/scripts/01c_voices.py audio/<file> --outdir out \
       [--bass-method auto|basic-pitch|pyin]
   ```
   Runs Demucs on stereo audio and caches the result by source hash and model
   in `<outdir>/.stems/`, then:
   - **melody**: pyin pitch tracking on the vocals stem → notes, pitch-class
     profile, phrase endings, key candidates. Primary key evidence.
   - **bass**: `scripts/bass.py`, which is event-based (Basic Pitch), **not**
     continuous F0 tracking. pyin on a plucked bass is systematically wrong:
     the 2nd harmonic usually outweighs the fundamental (octave flips D2/D3)
     and 100–180 ms notes are too short to track. The pipeline is
     Basic Pitch → octave folding into [C1, G3] → monophonization →
     sub-harmonic repair → chroma self-check. pyin is kept only as the
     degradation path (`--bass-method pyin`, or when basic-pitch is missing).
   Read the printed diagnostics and report them if unusual:
   - `octave_folded` / `register_dropped` — notes moved into bass register / discarded
   - `subharmonic` — notes lowered an octave because f0/2 dominated in both
     the head and tail windows (harmonic misdetection, pitch class unchanged)
   - `chroma_agreement` (0..1) — note pitch-class distribution vs. audio chroma.
     It is a **self-check**, not an accuracy score. On a real plucked-bass stem,
     ~0.75–0.85 is normal for Basic Pitch; pyin scores ~0.43 and must not be
     used as the primary path.
   Bass notes are the sole evidence for slash chords; no bass stem means no
   inversions (never invent them).
2d. **Chord quality (large vocabulary)** — order matters:
   - If engine `btc-170` is available (weights cached), **skip this step**: BTC
     already outputs 170-class labels and 02_format ignores the template file
     when the engine is BTC. BTC's vocabulary is still triads/7ths/sus/dim/aug;
     it cannot emit 9/11/13 or altered tones.
   - Otherwise run the offline fallback:
   ```
   <PY> -W ignore <skill-dir>/scripts/01d_quality.py audio/<file> out/<name>.raw.json --outdir out \
       [--vocabulary basic|extended]
   ```
   Keeps the input root and refines quality by chroma template matching. `basic`
   = 14 classes (triads, 7ths, sus, 6). `extended` adds 9/11/13 and alterations
   (`7b9`, `7#9`, `7#11`, `7b13`, `7b5`, `7#5`, `maj7#11`, `add9`, `6/9`, `7sus4`)
   for 36 classes total. Extended upgrades are **only allowed from a 7th or 6th
   base** and require the characteristic tone to be measurable: letting a plain
   triad jump to add9/6/9 measured worse (mirex 0.907 → 0.888 on POP909), so it
   is deliberately excluded. Family restriction (never flips the third), energy
   validation and per-quality margins still apply.
   To use it with BTC active, pass `run_all.py --extended-harmony`.
2e. **Transcription (扒谱, optional)**:
   ```
   <PY> -W ignore <skill-dir>/scripts/01e_transcribe.py audio/<file> --outdir out
   ```
   When starting from audio, use `run_all.py` to inspect instrumentation before
   chord analysis and separation. Check the `.instrumentation.json` report for
   the detected instrument families and routed profile. `stem_evidence` records
   what the same classifier hears in the aligned stems, including residual
   candidates in `other`. Confirm sources with the recording. The standalone
   transcriber defaults to the original audio. Add `--profile detailed`
   (or `run_all.py --transcription-profile detailed`)
   for six-source guitar and piano candidates. The four-source stems remain
   available for comparison. Compare suspect phrases against the mix and
   separated audio, and report leakage or missing notes as unresolved evidence.
   `candidates` stores estimated notes before filtering. `notes` is the event
   list used to build per-stem and combined MIDI. Matching bass observations
   from 2c are reused at default thresholds. The melody and vocal MIDI both
   exclude estimates near the separation floor based on the vocal stem and
   the local mix. Same-pitch vocal fragments are joined when pitch and level
   continue through the boundary. Guitar releases are reviewed against harmonic
   decay on the aligned guitar stem. `stems[].articulation` records changes
   applied before MIDI export. Treat the outputs as review drafts.
   If ADTOF is installed, set `ADTOF_BIN` or pass `--adtof-bin` to include the
   five-class drum candidate in the combined MIDI and on an unpitched staff.
   `--reduce-accompaniment-bleed` reviews detailed piano and guitar stems before
   transcription and records both source paths for comparison.
   For newly generated multitrack playback, use the relative stem loudness
   stored in `*.mix-balance.json`. Rebalance an existing performance MIDI
   explicitly with `--balance-stems` and its matching transcription.
   For an existing single-piano performance MIDI, use `transcription_score.py`
   with `--piano-midi` to create the editable piano draft and its PDF preview.

## Model fetching (shared, mirror-aware)

All remote weights go through `scripts/models.py` + `models/manifest.json`:

```
<PY> -W ignore <skill-dir>/scripts/models.py --status          # what's cached
<PY> -W ignore <skill-dir>/scripts/models.py --fetch-all       # download+verify
<PY> -W ignore <skill-dir>/scripts/models.py --check-updates   # HEAD-compare, no download
```

- Mirror: `CHORDS_HF_MIRROR` or `HF_ENDPOINT` (defaults to `https://hf-mirror.com`);
  set to `none` to force the official source.
- Every artifact is sha256-verified and atomically replaced; downloads resume.
- HF-repo models (BTC) are pinned to a **commit sha** in the manifest, never `main`.
- **Never let a download failure abort the pipeline** — each stage degrades:
  BTC-170 → madmom ensemble; structure → madmom beats; melody → bass only;
  large-vocab → template quality refinement; quality → raw maj/min;
  transcription → skipped. Always report which layer degraded and why.
3. **Format**:
   ```
   <PY> -W ignore <skill-dir>/scripts/02_format.py out/<name>.raw.json --outdir out
   ```
   Produces `<name>.chords.json` + `<name>.lab`. Automatically merges
   `<name>.struct.json`, `<name>.voices.json` and `<name>.quality.json` if
   present: chords get `bar`/`beat`/`section`/`bass_pc` and refined qualities,
   key inference fuses chord histogram + melody pitch-class profile +
   phrase-ending anchors, section-local keys are estimated, chord labels are
   respelled for the local key (B♭ not A♯) and inversions become slash chords
   (C:maj/E). `--bars`/`--struct`/`--voices`/`--quality` override auto-discovery.
4. **Summarize** (for the user's overview and your own quick reading):
   ```
   <PY> -W ignore <skill-dir>/scripts/03_summarize.py out/<name>.chords.json
   ```
4b. **Harmonic map** (bar grid + Roman numerals + repeated progressions):
   ```
   <PY> -W ignore <skill-dir>/scripts/04_map.py out/<name>.chords.json --outdir out
   ```
   Writes `<name>.map.md`: per-bar chord grid with Roman numerals under the
   section's local key, per-section progression chains and harmonic rhythm, and
   repeated n-gram progressions ranked by frequency. This is the file to read
   for "和声地图"/"扒谱" style questions — don't re-derive it by hand.
4c. **Local key audit + tonicization** (section keys are averages — verify them):
   ```
   <PY> -W ignore <skill-dir>/scripts/06_local_keys.py out/<name>.chords.json --outdir out
   ```
   Two independent outputs:
   - **coverage gaps**: sliding windows where the section key stops explaining
     the chord tones (coverage < 0.8 for ≥2 consecutive windows). Each gap gets
     the best local alternative and a `departure` / `relative` label; `relative`
     means the alternative shares the same pitch-class set (relative major/minor,
     no real modulation). Boundaries are ±window; the `worst window` column is
     the closest thing to the true pivot.
   - **tonicizations**: `dominant → target` resolutions (root up a fourth),
     excluding the section's own V→I and I→IV. `strong` = dominant 7th or a
     major triad on a degree that should be minor/dim (secondary dominant);
     `weak` needs context. Events inside a gap are marked with the gap's hint —
     the section key has already been shown to fail there.
   Writes `<name>.localkeys.md`. **Read this before writing about key**: a
   section key with low confidence or `key_source: stable` is often an average
   of two keys, and the gap table shows exactly where it breaks.
4d. **Section materials from melody + chords** (which sections reuse the same material):
   ```
   <PY> -W ignore <skill-dir>/scripts/07_sections.py out/<name>.chords.json --outdir out
   ```
   Clusters sections on **transposition-invariant melodic contour** (0.45) +
   pitch-class profile (0.30) + chord-degree profile (0.25), then cross-tabulates
   the result against the model's labels. Writes `<name>.materials.md`:
   - per-section table: material ID, model label, melodic direction
     (regression slope + phrase up/down), cadence degree;
   - material groups and a **label × material** matrix;
   - cross-label reuse (e.g. an outro that reuses the chorus melody);
   - pre-chorus candidates: section immediately before a chorus that ends on a
     dominant function and whose material is unique. A full-length verse is
     reported as `weak`, not as a confirmed pre-chorus.
   Contour is what actually separates sections: in testing, pitch-class profiles
   sat at 0.85+ even between verse and chorus, while contour reached 0.99 for
   repeated choruses and went negative across different materials. Melody from
   pyin can carry octave errors, so a single low score is a hint, not proof.
4e. **Score export** (MusicXML + tempo-mapped MIDI):
   ```
   <PY> -W ignore <skill-dir>/scripts/08_score.py out/<name>.chords.json --outdir out
   ```
   Reads detected downbeats and beats from `<name>.struct.json`
   (`chords.json` only stores the downbeat count) and quantizes to sixteenths
   with eighth-note triplets where both internal thirds have onset evidence.
   MusicXML and score MIDI use a steady tempo within each sustained tempo region.
   The sheet player follows the measured beat grid in original-recording mode.
   It writes:
   - `<name>.lead.musicxml` — melody + chord symbols + rehearsal marks + key changes;
   - `<name>.score.musicxml` — melody + bass + harmony **generated from chord
     symbols** (the part name says `generated`; it is not audio transcription);
   - `<name>.lead.mid` and `<name>.score.mid` — with tempo maps and time signatures.
   Score exports also write `.sheet.html` with engraved notation and `.pdf` for
   printing. Use the sheet pages to click a bar and switch between the original
   recording and the corresponding score MIDI without losing the score position.
   The lead-sheet MIDI plays the engraved melody. Chord symbols guide the reader.
   The transcription and piano draft exports provide the same sheet and PDF.
   Follow the [engraving and verification standard](references/engraving.zh-CN.md)
   when preparing or revising the reading score. Use its reproducible example
   and release checks for dense notation, and correct supported musical changes
   in the performance events before rebuilding the score and its playback.
   The transcription player also compares the original with `.performance.mid`,
   which uses the recording time axis. For a single mix or piano track the
   pipeline uses independent acoustic attacks, measured beats, and recurring
   subdivisions to refine that MIDI before selecting a melody. Check
   `.rhythm.struct.json` for triplet beat positions and individual timing edits.
   Use `--skip rhythm-snap` to retain detector timing. Both score exporters take
   `--performance-midi` and `--struct` to reuse the same MIDI and beat grid.
   If the melody stem is unavailable, the lead sheet uses a melody candidate from
   the matching note transcription. With no usable melody notes, deliver the
   harmonic map and analysis score.
   Complete measures fill the local meter. A reviewed pickup retains its actual
   duration before the first complete measure. Melody is folded into C3–C6 and
   octave-corrected. Requires `music21` (8.3.0 is the last release supporting
   Python 3.9). The step skips cleanly without it.
4f. **Human review page** (the "AI got it wrong, a human can check" artifact):
   ```
   <PY> -W ignore <skill-dir>/scripts/09_review.py out/<name>.chords.json --outdir out
   ```
   Writes `<name>.review.html`: section bands (label · material · key), chord lane
   (engine conflicts in orange), melody piano roll (octave-corrected notes in red),
   bass roll, bar grid and a section table. Self-contained — open it in any
   browser. Audit against this page before asserting anything about a passage.
4g. **Audio-following score player** (play the original, score follows):
   ```
   <PY> -W ignore <skill-dir>/scripts/11_player.py out/<name>.chords.json --outdir out --include-review
   ```
   Writes `<name>.player.html` plus a 96k AAC preview in `out/audio/` (ffmpeg;
   falls back to referencing the source file). The page draws the melody and bass
   on simplified staves, with bar/beat grid, key changes, chord symbols and
   section bands, all positioned by **seconds** so they stay in sync with audio.
   A red playhead moves with playback, the current notes and chord highlight, the
   view auto-scrolls, and clicking the score seeks. Space toggles play/pause.
   Note values are not drawn at all: dots only, with a white halo so they
   separate from the staff lines. Each note is engraved with the key signature
   of **its own section** (not the global key), and the signature glyphs are
   drawn at every key change; the section band shows label/material plus the
   key/mode and a coloured strip per key. Intra-section modulations found by
   `06_local_keys.py` are used when available, so a section that starts in one
   key and ends in another reads "Bb major → A major".
   Horizontal spacing carries timing. This is a readable pitch/timing map, not
   an engraving.
   The full pipeline embeds the note and drum review in this player.
4h. **Bundle** (one entry point for humans and agents):
   ```
   <PY> -W ignore <skill-dir>/scripts/10_bundle.py --outdir out
   ```
   Writes `out/index.html`, with a shared workspace for switching tracks and
   opening the timeline, score, analysis, review, and chord editor. Related
   scores, exports, and diagnostic files are in More outputs. Use repeatable
   `--track-dir` and `--review-dir` to bring existing folders into the same view.
   The workspace reads existing outputs. Give this path to a human first.
5. **Analyze / answer**: use the combined `<name>.analysis.md` from `run_all.py`
   for the meter/key timeline, harmonic map, local key audit, and section materials.
   For a disputed passage, run `cross_verify.py <name>.chords.json START END` with
   recording seconds. Use `--pitches MIDI ...` for targeted original-audio measurements.
   Use `--voice-check` to find stable vocal-stem pitches that conflict with or are
   absent from the transcription. Compare them to the original mix. The packet also
   includes note-derived chord candidates and possible same-voice step motion.
   Treat a 4→3 candidate as a suspension hypothesis and check preparation and bass.
   When BACHI is installed locally, run `bachi_evidence.py` on the chord analysis
   to add separate symbolic model estimates from the same transcribed notes.
   Use `--align-repeats` to retrieve evidence from the corresponding beat in other
   occurrences. The queried beats are excluded from alignment scoring. Check local
   differences, including root, quality, and bass after undoing transposition, and
   leave low-margin positions as search leads. Link the engraved sheet
   and PDF companions from `index.html` when delivering a score.
   Use `run_all.py AUDIO --harmony-review` to produce a separate whole-recording
   audition draft. To use existing analysis, run
   `review_publish.py <name>.chords.json NEW_OUTPUT --auto`.
   Review the source audio and alternatives in the resulting `index.html`.
   Choices can be exported as a manifest for `review_publish.py`, or published
   from a locally served review using `review_server.py NEW_OUTPUT`.
6. **Regression check (optional)**: with a reference annotation,
   ```
   <PY> -W ignore <skill-dir>/scripts/05_eval.py out/<name>.chords.json ref.lab --vocab mirex
   ```
   prints root/majmin/triad/sevenths/mirex scores (mir_eval) and writes
   `<name>.chords.eval.json`. Run this before/after changing engines instead of
   arguing from impressions.

6. **Dataset evaluation (regression baseline, not self-consistency)**:
   ```
   <PY> -W ignore <skill-dir>/scripts/12_eval_set.py pop909 \
       --dir .cache/eval/pop909 --songs 001,002,003 --limit 90 \
       --outdir out/eval --refine basic|extended|none [--fetch]
   ```
   Downloads/uses POP909 (MIT, pop songs with MIDI + chord annotations),
   synthesizes audio from the MIDI, runs `01_extract.py`, optionally
   `01d_quality.py` + `02_format.py`, and scores against the reference with
   mir_eval (root/majmin/mirex/sevenths/triads). Audio is synthesized, so the
   numbers are a **regression baseline**: compare the same table before/after a
   change. Current baseline (3 songs × 90 s, madmom ensemble):
   `root 0.919 / majmin 0.920 / mirex 0.907 (basic = extended) / 0.886 (raw)`.
   `05_eval.py` remains self-consistency only — never quote its 1.0000 as accuracy.

## Analysis requirements

- Answers must be grounded in the actual JSON data; cite chords with timestamps
  (e.g. `1:23.5 (83.5s) G:maj`).
- **Key is per-section, never per-song.** `song.key` is a duration-weighted
  summary, not an analysis unit — do not open a report with "this song is in X".
  Establish the tonic for each section first, then say how each section departs
  from it. A section can contain more than one tonic: `06_local_keys.py`'s
  coverage gaps expose those, and a section label like "B♭ (0.60)" is usually an
  average of two keys.
- **Tonicization ≠ modulation.** A brief `V/x → x` that returns to the section
  tonic is a tonicization; a sustained new tonic (and the section key that
  follows) is a modulation. Report the direction (toward vi, toward III, …) and
  how long it lasts. `06_local_keys.py` gives both, plus the return time.
- **Key evidence**: `song.key` fuses chord histogram, melody pitch-class profile
  and phrase-ending anchors. Report `song.key_candidates` and `tonic_evidence`
  when the top two are close — that usually means a relative major/minor or
  parallel-mode ambiguity. Never present a near-related-key guess as certain.
- **Sections**: use `structure.segments[].key/key_confidence` as a starting
  point, but treat `key_source: stable` as inherited, not measured — verify it
  against the coverage gaps before quoting it. `song.modulations` lists every
  distinct key found.
- **Structure labels are functional, not material.** A `chorus` label can cover
  several different melodies, and an `outro` can reuse the chorus material. Use
  `07_sections.py`'s label × material matrix before saying "the chorus returns";
  quote the material ID and the transposition if the repeat is shifted.
- **Pre-chorus** is only a pre-chorus if it is short, ends on a dominant function
  and has its own material. A full-length verse that happens to end on V is a
  verse; say so.
- **Do not claim transcription accuracy the pipeline cannot support.** The
  lead sheet and three-part review score contain an octave-corrected melody and
  bass. The three-part score adds harmony generated from chord symbols.
  The editable transcription draft contains pitched stem candidates. Piano and
  guitar attribution and voicings need verification against the recording.
  The draft omits drum notation and pitch bends. For the melody corrections,
  point at the expandable review in `<name>.player.html`.
- **Progressions**: prefer `04_map.py` output (`<name>.map.md`) — it already has
  the bar grid, Roman numerals and mined repeated n-grams. Do not re-derive the
  map by hand from raw chords.
- **Inversions**: labels with `/bass` are inversions confirmed by the bass stem;
  the `bass_pc` field is the raw low note when not a chord tone.
- Report structure: overview → key & modulations → section progression patterns
  (Roman numerals) → harmonic rhythm → cadences & highlights → low-confidence list.
- For long songs do not read all chords at once; start from `03_summarize.py`
  and `<name>.map.md`, then zoom into sections the question targets.

## Troubleshooting

- **The environment disappeared / `python.exe` not found**: this happened in
  testing when a conda install was being uninstalled under the running job.
  Just re-run `python scripts/setup_env.py` — model weights stay cached in
  `~/.cache/chords-analysis` and `~/.cache/torch`, so nothing large re-downloads.
  `run_all.py` runs a preflight check and says exactly which layer will degrade.
- madmom install/import failures are version-driven; the exact walls hit in
  real testing (Windows, Python 3.14 host):
  - Python ≥ 3.10: `ImportError: cannot import MutableSequence from collections`
    → must use Python 3.9 (`conda create -n chords39 python=3.9 -y`)
  - numpy ≥ 1.24: `np.float` removed → pin `numpy<1.24` (1.23.5 verified)
  - setuptools ≥ 81: `pkg_resources` removed → pin `setuptools<81`
  - default pip build isolation hides Cython → install madmom with
    `--no-build-isolation`, after `cython` and `numpy<1.24` are present
  - A newer host Python can bootstrap the isolated Python 3.9 runtime with `uv`.
- Audio decode failure: check ffmpeg is on PATH (librosa needs it for mp3/m4a;
  flac/wav decode natively).
- Obviously wrong results (all `N` or a single chord): warn the user that this engine
  performs poorly on pure percussion / dense electronic music. The `.lab` file can be
  hand-edited, then re-run 02_format.py.
