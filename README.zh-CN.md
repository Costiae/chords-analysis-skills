# chords-analysis-skills

[English](README.md) · **简体中文**

从录音识别和弦、调性、曲式与音符候选，也可以从现有谱面分析和声与声部进行。这个可移植的 [Agent Skill](https://agentskills.io) 会生成结构化证据、分析报告、同步试听页面和可编辑乐谱。也可以直接运行 Python 脚本。

## 安装技能

克隆仓库，把整个 `skills/chords-analysis/` 目录复制到代理的技能目录。

```sh
git clone https://github.com/Costiae/chords-analysis-skills.git
cd chords-analysis-skills
```

| 代理 | 项目级 | 全局 |
| --- | --- | --- |
| OpenCode | `.opencode/skills/chords-analysis/` | `~/.config/opencode/skills/chords-analysis/` |
| Claude Code | `.claude/skills/chords-analysis/` | `~/.claude/skills/chords-analysis/` |

其他兼容代理可以将该目录放在其技能搜索路径下，或者直接读取 [SKILL.md](skills/chords-analysis/SKILL.md)。可以请代理分析录音、复核乐谱，或准备五件乐队编配。

## 配置与运行

在 **Apple Silicon macOS** 或 **Linux** 上，从仓库根目录运行这些命令。

```sh
# Apple Silicon macOS，请使用原生 arm64 终端
brew install uv ffmpeg

bash deploy.sh
.venv39/bin/python -W ignore skills/chords-analysis/scripts/run_all.py \
  "audio/song.wav" --outdir out --lang zh-CN
```

在 **Windows** 上使用 PowerShell。

```powershell
powershell -ExecutionPolicy Bypass -File deploy.ps1
& ".\.venv39\Scripts\python.exe" -W ignore "skills\chords-analysis\scripts\run_all.py" `
  "audio\song.wav" --outdir out --lang zh-CN
```

音频分析结束后，打开 `out/index.html`。输入可以是一首录音或包含多首录音的目录。支持 WAV、MP3、FLAC、M4A、OGG、AIFF 等常见格式。

部署脚本会创建 Python 3.9 环境 `.venv39`，检查依赖能否导入，并下载模型清单中声明的权重。使用这个环境期间请保留 `.cache/python`。把 FFmpeg 加入 PATH 以支持音频转换和试听预览。madmom 编译问题可参阅[环境配置](skills/chords-analysis/SKILL.md#first-time-environment-setup)。在 macOS 上可用 `xcode-select --install` 安装编译工具。macOS 部署适用于原生 Apple Silicon 环境。

如果只复制了技能目录，在该目录运行 `python3 scripts/setup_env.py`，后续用脚本打印的解释器。Windows 上用 `python` 调用这个脚本。

## 选择输出语言

| 语言 | 参数 |
| --- | --- |
| 简体中文（默认） | `--lang zh-CN` |
| 英文 | `--lang en` |

`--language` 是别名。命令行参数优先于 `CHORDS_LANG` 环境变量。默认使用简体中文，环境变量的值不受支持时也会回退到简体中文。`en-US` 等地区写法会归一为英文，`zh` 及其地区变体会选择简体中文。

语言设置覆盖控制台分析摘要、Markdown 报告、产物索引、跟随播放页、音符与鼓点复核图、五线谱播放器、作曲分析复核页和生成的谱面标题。歌曲标题、和弦符号、模型标签和结构化数据保留原值。工具和模型的诊断消息可能采用各自的语言。

可以用已有结果重新生成中文报告和索引，无需重新跑识别模型：

```sh
PY=.venv39/bin/python
SCRIPTS=skills/chords-analysis/scripts
"$PY" "$SCRIPTS/04_map.py" "out/song.chords.json" --outdir out --combined \
  --local-keys "out/song.localkeys.json" --materials "out/song.materials.json" --lang zh-CN
"$PY" "$SCRIPTS/10_bundle.py" --outdir out --lang zh-CN
```

缺少对应的分析层时，省略可选的 JSON 参数。各脚本只会更新自己生成的文件，分别使用输出目录即可保留中英文两套结果。

## 查看输出

| 文件 | 内容 |
| --- | --- |
| `index.html` | 统一入口。曲目、时间轴、跟谱、分析、复核和和弦编辑在同页切换，导出和诊断位于「更多产物」 |
| `*.analysis.md` | 拍号与转调候选、小节和声、罗马数字、重复进行、局部调性覆盖和乐段材料 |
| `*.chords.json` / `*.lab` | 标准 [chords-v1 数据](skills/chords-analysis/references/schema.md)和带时间区间的 MIREX 和弦标注 |
| `*.instrumentation.json` / `*.voices.json` | 乐器族证据、分轨路线、对齐后的旋律和低音候选 |
| `*.transcription.json` / `*.performance.mid` / `*.rhythm.struct.json` | 模型检测结果、处理后的音符、原录音时间轴上的 MIDI，以及可用时的逐音时值复核 |
| `*.player.html` / `*.sheet.html` | 跟随录音查看和弦与音符。点击五线谱小节定位，有对应音轨时可以切换原曲与 MIDI |
| `*.lead.musicxml` / `*.score.musicxml` / `*.transcribed.musicxml` | 可编辑的功能谱、和声分析示意谱和转写草稿，以及可用时的 MIDI 与 PDF |
| `*.score-analysis.json` / `*.composition.json` / `*.score-review.html` | 谱面事件、古典／爵士／现代和声观察、逐小节复核 |

有 BTC 权重时，和弦识别结合 BTC-170 与 madmom CNN+CRF，否则回退到双 madmom 引擎。根音和三和弦骨架的一致率分别按时长加权。例如，`C:maj7` 与 `C:maj` 的三和弦骨架一致。可用各引擎的投票和 `conflict_share` 定位分歧，并对照录音检查七和弦、延伸音、乐器归属和复杂段落。分析谱里的和声声部由和弦符号生成。

## 转写与谱面复核

从统一页的「复核」进入原曲与谱面交叉核对。有人声分轨时可检查稳定音高与转写的分歧，点时间可跳到原曲。转写和弦备选显示同窗共响音符给出的候选。四度走向三度是待核对的旋律线索，需结合准备音和低音判断。

用 `cross_verify.py 曲目.chords.json 起始秒 结束秒 --voice-check --pitches 59 60` 查询同窗的人声测量和原曲频点。加 `--align-repeats` 可比较对应重复段，并在移调归一后对照根音、性质及低音。

若已安装 [BACHI](https://github.com/AndyWeasley2004/BACHI_Chord_Recognition) 及权重，可在 `run_all.py` 加 `--bachi-checkout 路径 --bachi-checkpoint 路径 --bachi-python 解释器路径`。已有转写可直接运行 `bachi_evidence.py 曲目.chords.json --checkout 路径 --checkpoint 路径 --python 解释器路径`，然后重新生成播放器。模型读取转写音符和节拍网格，结果作为谱面复核候选。

- 默认的 `auto` 模式使用本地 YAMNet 证据，在原音、四源和六源转写之间选择。可用 `--transcription-profile mix|standard|detailed` 手动指定。`--skip stems` 保留原音用于转写，节拍模型仍可能在内部使用分离。
- 详细分轨时可加 `--reduce-accompaniment-bleed`，对照钢琴与吉他原分轨和减串音版本。用 `--adtof-bin PATH` 或 `ADTOF_BIN` 加入五类鼓点候选，并导出与录音对齐的独立 `*.drums.midi`。
- 生成多轨回放 MIDI 时，用 FFmpeg 测量对齐分轨并匹配乐器间的相对响度。已有原时值 MIDI 可配合同一录音的转写和分轨，使用 `transcription_score.py --performance-midi take.mid --balance-stems` 重新校准。`*.mix-balance.json` 记录分轨测量值与各轨音量设置。
- 用 `transcription_score.py --performance-midi take.mid --track-gain bass=-7` 可按分贝微调指定 MIDI 轨。增益相对于输入 MIDI，调整后的通道音量同时写入原时值与记谱 MIDI。
- 记谱回放按录音拍点生成少量分段速度。已有原时值 MIDI 可用 `transcription_score.py --shape-cymbals` 从对应鼓轨重算通用镲片力度，加 `--hybrid-vocals` 可在谱面回放里切换到分离原唱与原时值 MIDI 伴奏的混合版本。
- 可播放谱面和 PDF 优先显示读谱需要的信息。乐队总谱使用缩写、钢琴大谱表和单谱表吉他，钢琴独奏的和声分析标注留在可编辑源谱，功能谱保留旋律、和弦与段落标记。
- 可用 `review_stem_releases.py take.mid excerpts.json revised.mid --report releases.json` 复核某件乐器的收音。JSON 的 `track` 是 MIDI 轨名，`performance_audio_start` 是原时值 MIDI 零点在录音中的位置。`excerpts` 每项填写片段的 `audio_start`、参考 MIDI 零点在录音中的位置 `reference_audio_start`、单轨参考 `reference_midi`，以及从 `audio_start` 开始且等长的至少两份 `stem_audio` WAV。文件路径相对于该 JSON。用 `transcription_score.py --performance-midi revised.mid` 从修订 MIDI 重新出谱。
- 安装 MuseScore Studio 后加 `--transcription-mscz` 可以导出可编辑工程。需要时用 `--musescore-bin` 或 `MUSESCORE_BIN` 指定程序。用 `--skip pdf` 跳过 PDF。
- 如需更正小节线或指定混合拍号，可传 `--meter-map meters.json`。`changes` 数组条目示例为 `{"bar":17,"numerator":6,"denominator":8}`。从第 1 小节开始，按小节号递增。可选的 `downbeats` 数组按升序提供录音中的时间（秒）。

已有的 MusicXML、MXL、MIDI、MSCZ、MSCX 或精简乐队事件 JSON 都可以交给同一个入口分析。若输入为 PDF 或图片谱面，请提供 `--omr-bin /path/to/audiveris`。

```sh
"$PY" "$SCRIPTS/run_all.py" score.musicxml --outdir out --lang zh-CN
"$PY" "$SCRIPTS/score_workbench.py" score.musicxml --audio recording.wav \
  --outdir out --serve --lang zh-CN
"$PY" "$SCRIPTS/transcription_score.py" "out/song.transcription.json" --mscz --lang zh-CN
"$PY" "$SCRIPTS/score_sheet.py" score.musicxml --midi score.mid --audio recording.wav --lang zh-CN
```

复核页可循环试听小节、修订音高并保存 JSON，再用 `--edits` 重算。用 `--order` 指定演奏时的反复顺序，用 `--anchors` 提供演奏时间轴与录音的对齐锚点。排版已有乐谱时，`score_sheet.py --audio-start` 可将第一个小节线对齐到录音。传入 `--midi` 会核对谱面和记谱 MIDI 的音高、起止时间。

参照[复杂谱面的出谱与验收规范](skills/chords-analysis/references/engraving.zh-CN.md)复现密集钢琴样例、核对谱面与记谱 MIDI，并检查原曲对照与走带。

单独导出转写时，可用 `--piano-midi` 排版含踏板事件的单钢琴 MIDI，或者用 `--piano-layout` 排版单轨钢琴转写。`--performance-midi` 接受原录音时间轴上的已核对 MIDI。`--review-motifs` 和可重复传入的 `--release-reference` 可补充节奏与结束时值的核对证据。独立导出用 `--no-rhythm-snap`，一键命令用 `--skip rhythm-snap`，可保留检测器的原始时值。复用已有节拍网格时，用 `--struct` 传入 `*.rhythm.struct.json`。重新生成草稿前，请将手工改谱另存为 MusicXML 或保存到 MSCZ 工程。

## 乐队编配与评测

音频命令加 `--prepare-band` 可运行详细分轨并生成 `*.band-evidence.json`。参照[随附的 Audio to Band Score 工作流](skills/chords-analysis/vendor/audio-to-band-score/SKILL.md)编写可编辑事件、生成 TAB、核对演奏可行性并导出 MuseScore、PDF 和 MIDI。用 `band_score.py --help` 查看命令。

`05_eval.py` 可与参考 MIREX `.lab` 比较。比较流水线自己生成的 JSON 与 LAB 可以检查内部一致性。`12_eval_set.py pop909` 使用 MIDI 合成音频，与外部和弦标注做回归评测。

```sh
"$PY" "$SCRIPTS/12_eval_set.py" pop909 --dir .cache/eval/pop909 --songs 001,002,003 \
  --limit 90 --outdir out/eval --refine basic --fetch
"$PY" "$SCRIPTS/transcription_eval.py" clips.json --output out/benchmark.json
```

评估真实录音的转写准确度时，请为 `transcription_eval.py` 提供独立的音符或鼓点标注。`transcription-benchmark-v1` 清单记录片段音频、参考标注和可选的现有预测。可选的 ADTOF 与 MT3-Infer 运行环境需要 Python 3.12 和 [requirements-transcription.txt](skills/chords-analysis/requirements-transcription.txt)。

## 在原分析里编辑和弦

打开曲目的跟随播放器，点「编辑和弦」。点选片段可试听，拖右边缘可移动与下一片段的分界，也可在播放头位置切分、合并相邻片段、循环试听或撤销和重做草稿。和弦输入支持 `Bb:maj/D`、`G:7` 和 `N` 等符号。

```bash
.venv39/bin/python skills/chords-analysis/scripts/timeline_edits.py "out/曲目.chords.json" --serve --lang zh-CN
```

用命令输出的本机网址打开播放器，点击「写回原分析」。导出的修订文件也可以用同一命令的 `--apply chord-timeline-edit.json` 写回。发布会重建原目录的和声报告、LAB、和弦谱和播放器，并在 `.chord-history/` 保存上一版。可用 `--restore-previous` 把上版和弦恢复为一个新版本。原录音、转写音符和演奏 MIDI 继续沿用既有结果。以同一录音重跑分析时会保留已发布的手动和弦。

## 模型与参考

- 用 `models.py --status`、`--fetch-all` 或 `--check-updates` 查看或获取[固定版本的模型权重](skills/chords-analysis/models/manifest.json)。用 `CHORDS_HF_MIRROR=none bash deploy.sh` 或 `deploy.ps1 -Mirror none` 访问 Hugging Face 官方端点。只安装依赖时可用 `--skip-weights` 或 `-SkipWeights`。Demucs 在首次使用时下载权重。
- 用 `01_extract.py --list-engines` 查看和弦识别器，用 `--engine a,b,c` 选择集成组合。完整流程见 [SKILL.md](skills/chords-analysis/SKILL.md)，数据格式见 [schema.md](skills/chords-analysis/references/schema.md)。

[MIT 许可证](LICENSE)
