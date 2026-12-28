# chords-analysis-skills

**English** · [简体中文](README.zh-CN.md)

Analyze chords, keys, form, and transcription candidates from recordings, or inspect the harmony and voice leading in an existing score. This portable [Agent Skill](https://agentskills.io) produces structured evidence, readable reports, synchronized playback, and editable scores. You can also run the Python scripts directly.

## Install the skill

Clone the repository and copy the entire `skills/chords-analysis/` directory into your agent's skills directory.

```sh
git clone https://github.com/Costiae/chords-analysis-skills.git
cd chords-analysis-skills
```

| Agent | Project | Global |
| --- | --- | --- |
| OpenCode | `.opencode/skills/chords-analysis/` | `~/.config/opencode/skills/chords-analysis/` |
| Claude Code | `.claude/skills/chords-analysis/` | `~/.claude/skills/chords-analysis/` |

For another compatible agent, install the directory where it discovers skills or point it at [SKILL.md](skills/chords-analysis/SKILL.md). Ask it to analyze a recording, review a score, or prepare a five-piece arrangement.

## Set up and run

Run these commands from the repository root on **Apple Silicon macOS** or **Linux**.

```sh
# Apple Silicon macOS, in a native arm64 terminal
brew install uv ffmpeg

bash deploy.sh
.venv39/bin/python -W ignore skills/chords-analysis/scripts/run_all.py \
  "audio/song.wav" --outdir out --lang en
```

On **Windows**, use PowerShell.

```powershell
powershell -ExecutionPolicy Bypass -File deploy.ps1
& ".\.venv39\Scripts\python.exe" -W ignore "skills\chords-analysis\scripts\run_all.py" `
  "audio\song.wav" --outdir out --lang en
```

Open `out/index.html` after an audio run. The input can be a recording or a directory of recordings. Common audio formats include WAV, MP3, FLAC, M4A, OGG, and AIFF.

Deployment creates a Python 3.9 environment in `.venv39`, verifies imports, and fetches the weights declared in the model manifest. Keep `.cache/python` while using that environment. Install FFmpeg on your PATH for audio conversion and playback previews. If madmom needs a compiler, see [environment setup](skills/chords-analysis/SKILL.md#first-time-environment-setup). On macOS, `xcode-select --install` supplies the build tools. The macOS deployment targets native Apple Silicon.

If you only copied the skill directory, run `python3 scripts/setup_env.py` from that directory and use the interpreter it prints. On Windows, invoke it with `python`.

## Choose the output language

| Language | Option |
| --- | --- |
| English | `--lang en` |
| Simplified Chinese (default) | `--lang zh-CN` |

`--language` is an alias. An explicit flag overrides `CHORDS_LANG`. The default is Simplified Chinese, including when an environment value is unsupported. Regional variants such as `en-US` normalize to `en`, and `zh` and its regional variants select Simplified Chinese.

This setting covers the console analysis summary, Markdown reports, output index, audio-following player, note and drum overview, engraved-score player, composition review, and generated score titles. Song titles, chord symbols, model labels, and structured data use their source values. Tool and model diagnostics may appear in their own language.

Reuse existing output to generate an English report and index without running the models again:

```sh
PY=.venv39/bin/python
SCRIPTS=skills/chords-analysis/scripts
"$PY" "$SCRIPTS/04_map.py" "out/song.chords.json" --outdir out --combined \
  --local-keys "out/song.localkeys.json" --materials "out/song.materials.json" --lang en
"$PY" "$SCRIPTS/10_bundle.py" --outdir out --lang en
```

Omit the optional JSON arguments if those layers are unavailable. Each renderer sets the language of the file it writes. Use separate output directories to keep both language versions.

## Read the outputs

| Open | To review |
| --- | --- |
| `index.html` | Switch tracks and open the timeline, score, report, review, or chord editor in one place. Downloads and diagnostics are under More outputs. |
| `*.analysis.md` | Meter and modulation candidates, measure-level harmony, Roman numerals, recurring progressions, local-key coverage, and section material |
| `*.chords.json` / `*.lab` | Canonical [chords-v1 data](skills/chords-analysis/references/schema.md) and MIREX time-aligned chord labels |
| `*.instrumentation.json` / `*.voices.json` | Instrument-family evidence, separation route, and aligned melody and bass candidates |
| `*.transcription.json` / `*.performance.mid` / `*.rhythm.struct.json` | Model detections and processed notes, recording-aligned performance MIDI, and note-level timing review where available |
| `*.player.html` / `*.sheet.html` | Follow chords and notes during playback. Use a staff view to click a measure and switch between recording and MIDI where available |
| `*.lead.musicxml` / `*.score.musicxml` / `*.transcribed.musicxml` | Editable lead sheet, harmony review score, and note transcription draft, with MIDI and printable PDF when available |
| `*.score-analysis.json` / `*.composition.json` / `*.score-review.html` | Score events, classical/jazz/modern harmony observations, and a measure-by-measure review |

The pipeline uses BTC-170 with madmom CNN+CRF when BTC weights are available, and two madmom engines as the fallback. Root and triad agreement are weighted by duration. For example, `C:maj7` and `C:maj` agree on the triad. Use engine votes and `conflict_share` to locate disagreements. Check sevenths, extensions, instrument assignments, and dense passages against the audio. The harmony staff in the analysis score is generated from chord symbols.

## Transcription and score review

Open **Review** in the bundle to inspect disagreements between measured vocal pitch and transcription, note-derived chord alternatives, and possible 4→3 melodic motion. Select a timestamp to seek in the recording.

Use `cross_verify.py track.chords.json START END --voice-check --pitches 59 60` to inspect the vocal stem and probe the original mix. Add `--align-repeats` to compare root, quality, and bass in aligned occurrences after accounting for transposition.

With [BACHI](https://github.com/AndyWeasley2004/BACHI_Chord_Recognition) and a checkpoint installed locally, pass `--bachi-checkout PATH --bachi-checkpoint PATH --bachi-python PATH` to `run_all.py`. For an existing transcription, run `bachi_evidence.py track.chords.json --checkout PATH --checkpoint PATH --python PATH` and rebuild the player. The model uses transcribed notes and the beat grid and adds candidates to the review.

- The default `auto` profile uses local YAMNet evidence to select original-audio, four-source, or six-source transcription. Override it with `--transcription-profile mix|standard|detailed`. Use `--skip stems` to keep the original mix for transcription. The beat model may still use internal separation.
- Add `--reduce-accompaniment-bleed` with detailed separation to compare the original guitar and piano stems with their spill-reduced versions. Use `--adtof-bin PATH` or `ADTOF_BIN` to include five-class drum candidates and a separate `*.drums.midi` on the recording timeline.
- New multitrack playback MIDI uses the aligned stems and FFmpeg to match each instrument's relative loudness. Use `transcription_score.py --performance-midi take.mid --balance-stems` to recalibrate an existing take with its matching transcription and stems. `*.mix-balance.json` records reference levels and per-channel volume settings.
- Use `transcription_score.py --performance-midi take.mid --track-gain bass=-7` to trim a named track by decibels relative to the input MIDI. The revised performance and notation MIDI both use the new channel level.
- Notation playback follows compact tempo segments fitted to recording beats. For an existing performance MIDI, `transcription_score.py --shape-cymbals` recalculates the generic cymbal velocities from its matching drum stem. Add `--hybrid-vocals` to include a score playback mode with the separated recording vocal and the performance MIDI accompaniment.
- Playable and printed scores use instrument abbreviations and a piano grand staff in band transcriptions. Guitar stays on one staff. Solo piano playback and print views leave automatic harmony labels in the editable source. Lead sheets show the melody, chord symbols and rehearsal marks.
- To review one instrument's releases, run `review_stem_releases.py take.mid excerpts.json revised.mid --report releases.json`. Set `track` to the MIDI track name and `performance_audio_start` to the recording time corresponding to MIDI time zero. Each entry in `excerpts` specifies `audio_start`, `reference_audio_start` (the recording time for zero in the reference MIDI), `reference_midi` (one pitched track), and `stem_audio` (at least two same-length WAVs aligned to `audio_start`). File paths are relative to the JSON. Give `revised.mid` to `transcription_score.py --performance-midi` to regenerate the score from the edited notes.
- Add `--transcription-mscz` with MuseScore Studio installed to export an editable project. `--musescore-bin` or `MUSESCORE_BIN` selects the executable where needed. Use `--skip pdf` to omit PDFs.
- Supply `--meter-map meters.json` for corrected barlines or mixed meter. Its `changes` array takes entries such as `{"bar":17,"numerator":6,"denominator":8}`. Start with bar 1 and use increasing bar numbers. An optional `downbeats` array supplies increasing recording times in seconds.

Analyze an existing MusicXML, MXL, MIDI, MSCZ, MSCX, or compact band-events JSON through the same entry point. For printed PDF or image scores, supply `--omr-bin /path/to/audiveris`.

```sh
"$PY" "$SCRIPTS/run_all.py" score.musicxml --outdir out --lang en
"$PY" "$SCRIPTS/score_workbench.py" score.musicxml --audio recording.wav \
  --outdir out --serve --lang en
"$PY" "$SCRIPTS/transcription_score.py" "out/song.transcription.json" --mscz --lang en
"$PY" "$SCRIPTS/score_sheet.py" score.musicxml --midi score.mid --audio recording.wav --lang en
```

The workbench can loop a measure, revise pitches, and save edits as JSON for `--edits`. Use `--order` for performed repeats and `--anchors` for recording-time anchors on the performed timeline. For an existing score, `score_sheet.py --audio-start` aligns the first barline to the recording. Supplying `--midi` checks the engraved pitches, attacks, and releases against the notation MIDI.

The [engraving and verification standard](skills/chords-analysis/references/engraving.zh-CN.md) includes a reproducible dense-piano example and checks for score layout, MIDI agreement, and recording comparison.

Standalone transcription export accepts `--piano-midi` for a single-piano MIDI with its pedal events, or `--piano-layout` for a one-track piano transcription. Use `--performance-midi` for reviewed note events on the recording timeline. `--review-motifs` and repeatable `--release-reference` add independent rhythm and release checks. Use `--no-rhythm-snap` in the standalone exporter or `--skip rhythm-snap` in the pipeline to retain detector timing. When reusing an existing beat grid, pass its `*.rhythm.struct.json` as `--struct`. Save manual notation edits to a separate MusicXML or an MSCZ project before regenerating the draft.

## Band arrangement and evaluation

Add `--prepare-band` to the audio command to run detailed separation and produce `*.band-evidence.json`. Follow the [bundled Audio to Band Score workflow](skills/chords-analysis/vendor/audio-to-band-score/SKILL.md) for editable event authoring, TAB, playability checks, and MuseScore/PDF/MIDI export. Run `band_score.py --help` for the exposed commands.

For chord regression, `05_eval.py` can compare with a reference MIREX `.lab`. Comparing the pipeline's own JSON and LAB checks consistency. The `12_eval_set.py pop909` benchmark compares against external annotations on audio synthesized from MIDI.

```sh
"$PY" "$SCRIPTS/12_eval_set.py" pop909 --dir .cache/eval/pop909 --songs 001,002,003 \
  --limit 90 --outdir out/eval --refine basic --fetch
"$PY" "$SCRIPTS/transcription_eval.py" clips.json --output out/benchmark.json
```

For measured transcription accuracy on recordings, supply independent note or drum annotations to `transcription_eval.py`. Its `transcription-benchmark-v1` manifest lists clip audio, reference annotations, and optional existing predictions. The optional ADTOF and MT3-Infer runners use a separate Python 3.12 environment with [requirements-transcription.txt](skills/chords-analysis/requirements-transcription.txt).

## Editing chords on the original timeline

Open the audio-following player and choose **Edit chords**. Select a clip to audition it, drag its right edge, split at the playhead, merge with the next clip, or undo and redo draft changes. Chord labels use the analysis vocabulary, such as `Bb:maj/D`, `G:7`, and `N`.

```bash
.venv39/bin/python skills/chords-analysis/scripts/timeline_edits.py "out/track.chords.json" --serve
```

Open the local URL printed by the command and choose **Save to analysis** to rebuild the report, LAB, chord scores, and player in the original directory. You can also export a patch and use `--apply chord-timeline-edit.json`. Publication retains a backup in `.chord-history/`. Use `--restore-previous` to bring the preceding chord timeline back as a new revision. Rerunning the same recording retains the published manual chord timeline.

## Models and reference

- Use `models.py --status`, `--fetch-all`, and `--check-updates` to inspect or fetch [pinned weights](skills/chords-analysis/models/manifest.json). Use `CHORDS_HF_MIRROR=none bash deploy.sh` or `deploy.ps1 -Mirror none` for the official Hugging Face endpoint. Use `--skip-weights` or `-SkipWeights` for a dependency-only install. Demucs fetches its checkpoint on first use.
- Run `01_extract.py --list-engines` to inspect available chord detectors and use `--engine a,b,c` to choose an ensemble. See [SKILL.md](skills/chords-analysis/SKILL.md) for the full workflow and [schema.md](skills/chords-analysis/references/schema.md) for the data contract.

[MIT License](LICENSE)
