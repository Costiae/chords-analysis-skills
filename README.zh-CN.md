# chords-analysis-skills

[English](README.md) · **简体中文**

从录音识别和弦、调性、曲式、节拍与多声部音符候选，或对现有谱面做和声与声部进行复核。项目以可移植的 [Agent Skill](https://agentskills.io) 组织，生成可追溯的结构化证据、中英文分析报告、同步试听页面和可编辑乐谱，也可直接运行 Python 脚本。

## 安装技能

```sh
git clone https://github.com/Costiae/chords-analysis-skills.git
cd chords-analysis-skills
```

将整个 `skills/chords-analysis/` 目录复制到代理的技能目录：

| 代理 | 项目级 | 全局 |
| --- | --- | --- |
| OpenCode | `.opencode/skills/chords-analysis/` | `~/.config/opencode/skills/chords-analysis/` |
| Claude Code | `.claude/skills/chords-analysis/` | `~/.claude/skills/chords-analysis/` |

其他兼容代理将该目录放到技能搜索路径，或直接读取 [SKILL.md](skills/chords-analysis/SKILL.md)。

## 部署与运行

### 首次部署

在 **Apple Silicon macOS** 或 **Linux** 根目录运行：

```sh
# Apple Silicon macOS（原生 arm64 终端）
brew install uv ffmpeg

bash deploy.sh
```

在 **Windows** 上使用 PowerShell：

```powershell
powershell -ExecutionPolicy Bypass -File deploy.ps1
```

部署会创建 Python 3.9 虚拟环境 `.venv39`，检查依赖导入并按 [模型清单](skills/chords-analysis/models/manifest.json) 下载固定版本权重。使用期间请保留 `.cache/python`；FFmpeg 需在 `PATH` 中。如果只复制了 `skills/chords-analysis/`，在该目录运行 `python3 scripts/setup_env.py`（Windows 用 `python`），后续使用脚本输出的解释器路径。

### 运行分析

输入可以是单首音频、音频目录（WAV/MP3/FLAC/M4A/OGG/AIFF），或已有谱面（MusicXML/MXL/MIDI/MSCZ/MSCX/乐队事件 JSON；PDF/图片需加 `--omr-bin`）。完成后打开 `out/index.html`。

**具备音频理解能力的模型（推荐先听辨配器，再启用 `--audio-model`）：**

```sh
# 乐队录音（模型听辨确认编制后直接指定 profile）
.venv39/bin/python -W ignore skills/chords-analysis/scripts/run_all.py \
  "audio/band.wav" --outdir out --audio-model --transcription-profile detailed --lang zh-CN

# 钢琴独奏（跳过 YAMNet 与分轨，保留钢琴大谱表与节奏吸附）
.venv39/bin/python -W ignore skills/chords-analysis/scripts/run_all.py \
  "audio/piano.wav" --outdir out --audio-model --piano-solo --lang zh-CN
```

**纯文本模型或独立 CLI 运行：**

```sh
.venv39/bin/python -W ignore skills/chords-analysis/scripts/run_all.py \
  "audio/song.wav" --outdir out --lang zh-CN
```

也可以设置环境变量 `CHORDS_AUDIO_MODEL=1` 等效于 `--audio-model`。

## 模块分层（核心 vs 可选）

`run_all.py` 按层执行，每层均可独立降级；`--skip` 可跳过指定模块，`--audio-model` 模式下可用 `--include` 单独重新开启可选模块。

| 层级 | 模块 / 脚本 | 作用 | `--audio-model` 默认状态 |
| --- | --- | --- | --- |
| 核心 | `01_extract.py` | BTC-170 + madmom 双引擎和弦集成投票与冲突区间 | 开启 |
| 核心 | `01b_structure.py` | all-in-one-infer 拍点、下拍、BPM、拍号与曲式段落 | 开启 |
| 核心 | `01c_voices.py` | Demucs 分轨、人声旋律与 Basic Pitch 低音候选（`mix` 跳过） | 开启（按 profile） |
| 核心 | `01e_transcribe.py` | Basic Pitch 原音 / 四源 / 六源音符转写（可选 ADTOF 鼓点） | 开启 |
| 核心 | `02_format.py` | 融合生成标准 `chords-v1` 与 `.lab` | 开启 |
| 核心 | `06_local_keys.py` | 滑窗调性覆盖缺口与属方向离调/转调核验 | 开启 |
| 核心 | `04_map.py` | 小节和声网格、罗马数字、重复进行与合并报告 `*.analysis.md` | 开启 |
| 核心 | `08_score.py` / `transcription_score.py` | 功能谱、和声示意谱、转写谱（MusicXML / MIDI / HTML / PDF） | 开启 |
| 核心 | `11_player.py` / `10_bundle.py` | 跟随试听页、五线谱播放页与统一入口 `index.html` | 开启 |
| 核心取证 | `cross_verify.py` | 定向频点测量、`--voice-check` 人声核查、`--align-repeats` DTW 跨遍对齐 | 按需调用 |
| 可选 | `instrumentation` (`instrumentation.py`) | YAMNet 配器识别与自动分轨路由（纯音频模型直接听辨即可替代，避免误路由串音） | **默认关闭** |
| 可选 | `materials` (`07_sections.py`) | 旋律轮廓材料聚类（缺失时 `cross_verify --align-repeats` 自动回退到结构同标签段落） | **默认关闭** |
| 可选 | `quality` (`01d_quality.py`) | Chroma 模板和弦性质扩展（BTC 可用时默认跳过；`--extended-harmony` 可显式启用） | **默认关闭** |
| 可选 | `summary` (`03_summarize.py`) | 控制台纯文本摘要 | **默认关闭** |
| 可选 | `score-analysis` (`score_workbench.py` 作用于生成谱) | 对和弦符号生成的 `*.score.musicxml` 自动跑作曲分析（直接输入真实谱面时不受影响） | **默认关闭** |
| 可选 | `review_auto.py` (`--harmony-review`) | 全曲和弦自动修补试听稿（音频模型直接听辨 + `cross_verify.py` 即可） | **默认关闭** |

## 主要产物

| 文件 | 内容 |
| --- | --- |
| `index.html` | 统一入口：曲目切换、时间轴、跟谱、分析、复核与和弦编辑；其余导出在「更多产物」 |
| `*.analysis.md` | 拍号与转调候选、小节和声网格、罗马数字、重复进行、局部调性缺口与乐段材料 |
| `*.chords.json` / `*.lab` | 标准 [chords-v1](skills/chords-analysis/references/schema.md) 数据与 MIREX 时间标注 |
| `*.voices.json` / `*.instrumentation.json` | 分轨后的旋律与低音候选；启用配器模块时的乐器族证据与分轨路由 |
| `*.transcription.json` / `*.performance.mid` / `*.rhythm.struct.json` | 音符检测与过滤结果、录音时间轴上的 MIDI 及节拍对齐修订 |
| `*.player.html` / `*.sheet.html` | 跟随原曲的和弦/音符视图与可点击小节的五线谱试听页 |
| `*.lead.*` / `*.score.*` / `*.transcribed.*` | 功能谱、和声分析示意谱（伴奏由和弦符号生成）和转写草稿的 MusicXML / MIDI / PDF |
| `*.score-analysis.json` / `*.composition.json` / `*.score-review.html` | 既有谱面的事件、古典/爵士/现代和声观察与逐小节复核页 |

## 常用工作流

### 1. 争议段落交叉核对与回听

```sh
PY=.venv39/bin/python
SCRIPTS=skills/chords-analysis/scripts

# 定向检查原音频点、人声分轨残差与跨遍重复
"$PY" -W ignore "$SCRIPTS/cross_verify.py" "out/song.chords.json" 43.55 44.43 \
  --voice-check --align-repeats --pitches 59 60

# 音频模型批量复核：自动筛出高风险争议窗并切出原音/分轨短 WAV + 证据包
"$PY" -W ignore "$SCRIPTS/audio_review_pack.py" "out/song.chords.json" \
  --outdir out/song.audio-review --max-spans 10 --align-repeats
```

- 也可接入本地 [BACHI](https://github.com/AndyWeasley2004/BACHI_Chord_Recognition) 提供独立的符号域和弦候选：`run_all.py` 加 `--bachi-checkout PATH --bachi-checkpoint PATH [--bachi-python PY]`，或对已有结果单独运行 `bachi_evidence.py`。
- 如需生成离线和声审核稿：运行 `review_publish.py out/song.chords.json out/review --auto`，并用 `review_server.py out/review` 本地审阅与发布。

### 2. 在原分析里直接编辑和弦时间轴

在 `*.player.html` 中点击「编辑和弦」可切片、拖拽边界、合并、循环试听与撤销；启动本地服务后可直接写回原分析并保留 `.chord-history/` 历史版本：

```sh
.venv39/bin/python skills/chords-analysis/scripts/timeline_edits.py \
  "out/song.chords.json" --serve --lang zh-CN
```

支持 `--apply chord-timeline-edit.json` 离线应用，或 `--restore-previous` 恢复上一版。重跑同一录音时会自动保留已发布的手动和弦。

如需修订**转写音符**（联动同步人声/低音与斜杠转位）或**下拍/拍号网格**（保留已发布手动和弦并重算全曲小节与谱面），使用 `analysis_edits.py`（自动备份到 `.note-history/` 与 `.meter-history/`）：

```sh
"$PY" -W ignore "$SCRIPTS/analysis_edits.py" "out/song.chords.json" --apply-notes note-edits.json
"$PY" -W ignore "$SCRIPTS/analysis_edits.py" "out/song.chords.json" --apply-meter meter-edits.json
"$PY" -W ignore "$SCRIPTS/analysis_edits.py" "out/song.chords.json" --restore-notes   # 或 --restore-meter
```

### 3. 既有谱面分析与对齐复核

```sh
"$PY" -W ignore "$SCRIPTS/run_all.py" score.musicxml --outdir out --lang zh-CN
"$PY" -W ignore "$SCRIPTS/score_workbench.py" score.musicxml --audio recording.wav \
  --outdir out --serve --lang zh-CN
```

支持 `--order`（反复顺序）、`--anchors`（谱面与录音锚点）、`--edits`（保存后的音高修订重算）与 `--omr-bin`（Audiveris 识别 PDF/图片）。复杂谱面排版与 MIDI 一致性验收见 [出谱与验收规范](skills/chords-analysis/references/engraving.zh-CN.md)。

### 4. 转写微调、重出谱与乐队编配

- **分轨与鼓点**：`run_all.py` 支持 `--transcription-profile mix|standard|detailed`、`--reduce-accompaniment-bleed`（减弱钢琴/吉他互串）、`--balance-stems`（按对齐分轨响度平衡 MIDI）、`--adtof-bin PATH` / `ADTOF_BIN`（五类鼓点）、`--meter-map meters.json`（手动拍号/下拍）、`--transcription-mscz`（导出 MuseScore 工程）。
- **独立重出谱与回放调节**：`transcription_score.py` 支持 `--performance-midi`、`--piano-midi`、`--piano-layout`、`--balance-stems`、`--track-gain bass=-7`、`--shape-cymbals`、`--hybrid-vocals`、`--no-rhythm-snap`、`--mscz`；单乐器收音复核见 `review_stem_releases.py --help`。
- **五件乐队编配**：`run_all.py` 加 `--prepare-band` 生成 `*.band-evidence.json`，随后按 [Audio to Band Score 工作流](skills/chords-analysis/vendor/audio-to-band-score/SKILL.md) 使用 `band_score.py` 编写事件、核对演奏可行性并导出总谱。

### 5. 回归与转写评测

```sh
# POP909 合成音频回归基线
"$PY" -W ignore "$SCRIPTS/12_eval_set.py" pop909 --dir .cache/eval/pop909 \
  --songs 001,002,003 --limit 90 --outdir out/eval --refine basic --fetch

# 与参考 .lab 对比（含斜杠低音/转位、边界容差 F1、错误类型拆解）或跑多片段清单
"$PY" -W ignore "$SCRIPTS/05_eval.py" out/song.chords.json ref.lab --vocab mirex --markdown out/eval.md
"$PY" -W ignore "$SCRIPTS/05_eval.py" --manifest benchmark.json --out out/bench.eval.json --markdown out/bench.md

# 独立真实录音音符与鼓点评测 / 校验产物一致性（schema + SHA-256）
"$PY" -W ignore "$SCRIPTS/transcription_eval.py" clips.json --output out/benchmark.json
"$PY" -W ignore "$SCRIPTS/pipeline_io.py" verify out/song.chords.json --audio audio/song.wav

# 运行全套单元测试
"$PY" -W ignore -m unittest discover -s skills/chords-analysis/scripts -p 'test_*.py'
```

可选的 ADTOF / MT3-Infer 评测环境需 Python 3.12 与 [requirements-transcription.txt](skills/chords-analysis/requirements-transcription.txt)。

## 输出语言与模型权重

- **语言**：支持 `--lang zh-CN`（默认）与 `--lang en`（别名 `--language`，优先于 `CHORDS_LANG`）。对已有产物切换语言无需重跑识别模型，重跑 `04_map.py --combined` 与 `10_bundle.py` 即可。
- **权重管理**：`models.py --status` / `--fetch-all` / `--check-updates` 管理 [manifest.json](skills/chords-analysis/models/manifest.json) 中固定版本的权重（默认使用 `hf-mirror.com`，设 `CHORDS_HF_MIRROR=none` 切回官方源；`deploy.sh --skip-weights` 可仅装依赖）。Demucs 权重在首次分轨时自动获取。
- **详细规范**：代理执行细则见 [SKILL.md](skills/chords-analysis/SKILL.md)，数据契约见 [schema.md](skills/chords-analysis/references/schema.md)，设计与演进见 [ROADMAP.md](ROADMAP.md) 与 [联合分析与复核方案](docs/harmonic-inference-and-verification.zh-CN.md)。

[MIT 许可证](LICENSE)
