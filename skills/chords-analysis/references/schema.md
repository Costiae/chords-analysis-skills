# 数据格式与产物契约

本文件记录 `chords-analysis` 流水线实际读写的核心 JSON schema 与主要产物，均以脚本实际输出为准。

## 1. `chords-v1`（`<name>.chords.json`）

流水线的权威和声与结构汇总文件，由 `02_format.py` 融合各上游层生成（手动编辑发布后由 `timeline_edits.py` 更新）。

```json
{
  "schema": "chords-v1",
  "song": {
    "title": "track",
    "source_file": "audio/track.wav",
    "source_sha256": "<sha256>",
    "duration_sec": 251.893,
    "engine": "btc-170+madmom-cnn",
    "key": "C minor",
    "key_ambiguous": false,
    "key_by_section": { "C minor": 142.1, "C# minor": 109.8 },
    "key_candidates": [{ "key": "C minor", "score": 0.935, "diatonic": 0.775, "tonic_evidence": 0.222 }],
    "key_evidence": { "chords": true, "melody": true },
    "modulations": ["C minor", "C# minor"],
    "key_changes": [{ "time": 142.1, "from": "C minor", "to": "C# minor", "evidence_end": 160.4, "chords": 31, "margin": 0.366 }],
    "tempo_bpm": 105.0,
    "meter": 4
  },
  "chords": [
    {
      "start": 4.722,
      "end": 5.833,
      "label": "C:min",
      "bar": 2,
      "beat": 4,
      "section": "intro",
      "bass_pc": 0,
      "bass_share": 1.0,
      "meter": [4, 4],
      "confidence": "conflict",
      "conflict_share": 0.34,
      "key_context": "C minor"
    }
  ],
  "stats": { "total_chords": 306, "unique_labels": ["..."], "chord_histogram": { "C:min": 42.1 } },
  "ensemble": {
    "engines": ["btc-170", "madmom-cnn"],
    "agreement": 0.52,
    "root_agreement": 0.609,
    "compared_seconds": 251.9,
    "root_conflict_seconds": 98.6,
    "quality_conflict_seconds": 22.4,
    "conflict_seconds": 121.0,
    "intervals": []
  },
  "structure": { "engine": "allin1", "bpm": 105.0, "meter": 4, "meter_map": [], "meter_review": [], "tempo_range": [], "tempo_curve": [], "downbeats": 102, "segments": [] },
  "voices": {},
  "transcription": {},
  "instrumentation": {}
}
```

### 关键字段约定

- **`chords[].label`**：MIREX 格式 `根音:音质[/低音]`，无和弦记 `N`。斜杠低音仅在 `bass_share ≥ 0.5` 时写入，并按和弦音级拼写（如 `C#:maj/E#` 而非 `/F`，见 `harmony.spell_interval()`）。
- **`chords[].confidence` & `conflict_share`**：`"conflict"` 表示该和弦与 `ensemble.intervals` 中的分歧区间重叠（根音分歧或三和弦骨架分歧均计入，`C:maj7` 与 `C:maj` 骨架一致）；`conflict_share` 为重叠时长占比。
- **`ensemble`**：分别按时长加权统计 `root_agreement`（根音一致率）与 `agreement`（三和弦骨架一致率），并拆出 `root_conflict_seconds` 与 `quality_conflict_seconds`。一致率代表模型间共识，不是校准后的正确概率。
- **`song.key` 与 `structure.segments[].key`**：`song.key` 仅是全曲时长加权摘要，分析必须从乐段级 `segments[].key` 出发。`key_source` 取值 `estimated`（本段独立判定）、`stable`（平滑防关系调摇摆）、`inherited`（段短沿用相邻段）。段界转调候选见 `song.key_changes`；段内失配见 `localkeys-v1`。
- **`structure.meter_map`**：优先使用 `[{bar, time, numerator, denominator, source}]` 读取拍号变化（`source` 为 `beat_tracking`、`activation_decode` 或 `manual`）；`structure.meter` 仅保留首个拍号分子作兼容。完整拍点/下拍数组保存在 `<name>.struct.json`。
- **`quality`（可选）**：仅当运行 `01d_quality.py` 且结果被采纳时写入；`extended` 仅允许从七/六和弦升级，不允许三和弦直接跳至 `add9`/`6/9`。
- **`instrumentation`（可选）**：仅当未跳过 `instrumentation` 模块时嵌入摘要与 `report` 文件名；`--audio-model` 模式下默认省略。
- **`timeline_edit`（可选）**：经 `timeline_edits.py` 发布人工修订后写入 `source_sha256` 等元数据；同一录音重跑 `02_format.py` 时会保留该修订时间轴，旧版本备份于 `.chord-history/`。

## 2. `voices-v1`（`<name>.voices.json`）

由 `01c_voices.py` 生成，包含 `stem_model`、`source_sha256`、`separation`、`stem_take`、`melody` 与 `bass`：

- **`melody`**：来自人声分轨的 pyin 音高追踪，提供 `notes`（`{start, end, midi, name}`）、`pitch_class_profile`、`phrase_endings` 与 `key_candidates`。
- **`bass`**：主路径为 `bass.py`（Basic Pitch → 折返 `[C1, G3]` → 单声部化 → 子谐波修复），pyin 仅为降级路径。关键诊断字段：`method`、`raw_notes`、`octave_folded`、`register_dropped`、`subharmonic_fixes`、`register`、`chroma_agreement`（0..1 自检一致性，低于 0.6 需提示低音线索不可靠）。

## 3. `instrumentation-v1`（`<name>.instrumentation.json`，可选）

由 `instrumentation.py`（YAMNet ONNX）生成，在 `--audio-model` 或 `--skip instrumentation` 下不运行。核心字段：`source_sha256`、`status`、`ensemble`（`solo-candidate`/`percussion`/`mixed`/`uncertain`）、`recommended_profile`、`families[]`、`windows[]`、`routing`（含 `profile`/`stems`/`separation_models`/`piano_solo`）及分轨后补充的 `stem_evidence`。

## 4. `transcription-v1`（`<name>.transcription.json`）

由 `01e_transcribe.py` 生成，记录 `engine`、`profile`（`mix`/`standard`/`detailed`）、`status`、`source_sha256`、`separations`（`separation-v1` 清单，保证各分轨同起点/采样率/帧数）、`stems`（含 `note_source`: `voices` 或 `basic-pitch`、`articulation` 调整记录）、`candidates`（过滤前）、`notes`（过滤后，供导出 MIDI）与相对路径 `midi`。若启用 `--adtof-bin`，包含鼓点事件并输出 `*.drums.midi`。

## 5. `localkeys-v1`（`<name>.localkeys.json`）与 `materials-v1`（`<name>.materials.json`，可选）

- **`localkeys-v1`**（`06_local_keys.py`）：
  - `breaks[]`：滑窗（默认 10s/4s）覆盖率低于 `threshold`（0.8）的区间，含 `worst_start`、`alt_key`、`gain`、`relation`（`departure` 真换调 / `relative` 同音集关系调）与 `alt_reliable`。
  - `events[]`：属方向离调/转调事件，含 `degree`（一律相对段级调）、`target_key`、`strength`（`strong`/`weak`）、`back_to_tonic`、`kind`（`tonicization`/`prolonged`/`modulation`）与 `in_break`。
  - `key_changes[]`：段界转调候选。
- **`materials-v1`**（`07_sections.py`，`--audio-model` 下默认关闭）：基于 16 点旋律轮廓（0.45）+ 音级分布（0.30）+ 和弦级数（0.25）的乐段聚类，含 `segments[]`（含 `material`/`transposition`/`end_degree`）、`materials[]` 与 `pre_chorus_candidates[]`。

## 6. `cross-verification-span-v1`（`cross_verify.py` 标准输出）

单次时间窗取证包，按原录音秒数锚定：

- `artifacts`：各 sidecar 文件的存在状态与 SHA-256 匹配校验（防混用不同录音或旧网格）。
- `chord_estimates` / `engine_votes` / `note_estimates`（保留 `copied_from` 同源标记）/ `comparisons`（争议和弦的区分音与匹配音符）/ `no_chord_claims`（区分延音重叠与新起奏）。
- `score_evidence`：`symbolic_chord_candidates`（共响音符和弦候选）、`bachi_candidates`（已运行 `bachi_evidence.py` 时）、`melody_step_motion`（含 4→3 挂留假设）、`vocal_residual`（启用 `--voice-check` 时的稳定人声残差测量）。
- `original_mix_probe`（启用 `--pitches` 时）：原曲单声道 Hann 窗 `rms_dbfs`、`all_samples_zero` 与指定 MIDI 频点强度。
- `repeat_alignment`（启用 `--align-repeats` 时）：节拍色度 subsequence DTW 跨遍对齐结果、移调量与另一遍和弦/音符对照；无 `.materials.json` 时自动回退至 `struct.json` 同标签段落。

## 7. 乐谱、播放与谱面复核产物

| 文件 / Schema | 说明 |
| --- | --- |
| `<name>.score.json` (`score-v1`) | `08_score.py` 元数据：`bars`、`meter_map`、`quantization`（1/16 含三连音）、`parts`、`checks`（谱面自检，非精度指标）、`files` |
| `<name>.lead.*` / `<name>.score.*` | 功能谱（旋律+和弦符号+排练号）与三声部示意谱（旋律+低音+**由和弦符号生成的和声声部**），含 `.musicxml`/`.mid`/`.sheet.html`/`.pdf` |
| `<name>.transcribed.*` / `*.performance.mid` / `*.rhythm.struct.json` | `transcription_score.py` 转写草稿（含可选 `.mscz`）、录音时间轴演奏 MIDI 与节奏吸附/三连音记录 |
| `<name>.mix-balance.json` | 各对齐分轨响度测量与多轨 MIDI 通道音量校准记录 |
| `<name>.score-analysis.json` (`score-analysis-v1`) | 谱面实音/记写音、四分音符有理数时值（`*_q`）、小节与记号；用于既有谱面输入（音频跑 `run_all.py --audio-model` 时默认不对生成谱自动运行） |
| `<name>.alignment.json` (`score-alignment-v1`) | 演奏反复顺序小节与录音秒数的拍位映射 |
| `<name>.composition.json` (`composition-analysis-v1`) | `harmony_windows`、`voice_motion`、`pairwise_voice_leading`、`motives` 与 `texture` 观察 |
| `score-edits-v1` | 绑定 `source_sha256` 的 `(part, event)` 音高修订补丁，可交给 `score_workbench.py --edits` 重算 |
| `<name>.player.html` / `<name>.review.html` / `index.html` | 录音同步播放器（内嵌复核面板与和弦编辑器）、独立音符/鼓点复核页、统一工作区入口 |
| `<name>.analysis.md` | `04_map.py --combined` 生成的合并分析报告 |
| `<name>.run.json` (`pipeline-run-v1`) | `run_all.py` 运行清单：`run_id`、起止时间、输入 SHA-256、选项、各阶段状态（`ok`/`degraded`/`skipped`/`failed`/`blocked`）与产物校验摘要（`artifact-check-v1`） |
| `review-pack.json` (`audio-review-pack-v1`) | `audio_review_pack.py` 多模态争议复核包：高风险窗口列表、原音/分轨短 WAV 切片路径、窗内偏移及 `cross_verify` 证据摘要 |
| `note-edits-v1` / `meter-edits-v1` | `analysis_edits.py` 的音符（`add`/`replace`/`delete`）与下拍/拍号修订补丁，备份存于 `.note-history/` 与 `.meter-history/` |
| `<name>.chords.eval.json` (`chord-eval-v2` / `chord-eval-set-v1`) | `05_eval.py` 评分输出：保留斜杠低音的 `mir_eval` 分数、`bass_metrics`、`boundary_metrics`、7 类 `error_breakdown`、`top_error_spans` 与可选 `beat_metrics` / 多片段分组聚合 |
| `out/eval/<dataset>.<tag>.eval.json` (`eval-set-v1`) | `12_eval_set.py`（POP909 合成回归）评分输出 |
