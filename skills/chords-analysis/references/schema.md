# 和弦数据 JSON 格式 (chords-v1)

本工作流的标准交换格式。所有引擎输出统一归一化到该 schema,LLM 分析环节读写此格式。

## 顶层结构

```json
{
  "schema": "chords-v1",
  "song": {
    "title": "歌名(来自文件名,可人工改)",
    "source_file": "audio/xxx.mp3",
    "duration_sec": 213.4,
    "engine": "madmom-dcchord|madmom-cnn|chordino|manual",
    "analyzed_at": "2026-10-30T12:00:00",
    "key": "C major",          // 可选,由 03_analyze.py 推断
    "tempo_bpm": 120.0         // 可选
  },
  "chords": [
    { "start": 0.0, "end": 1.6, "label": "N",        "bar": null, "beat": null },
    { "start": 1.6, "end": 2.5, "label": "F:maj",    "bar": 1,    "beat": 1 }
  ],
  "sections": [                // 可选,歌曲段落结构
    { "start": 0.0, "end": 15.2, "name": "intro" },
    { "start": 15.2, "end": 45.0, "name": "verse" }
  ],
  "stats": {                   // 由 02_format.py 生成
    "total_chords": 87,
    "unique_labels": ["C:maj", "G:maj", "A:min"],
    "chord_histogram": { "C:maj": 21, "G:maj": 18 }
  }
}
```

## 字段说明

- `chords[].label`:MIREX 格式 `根音:音质`,根音为 `A..G` 可带 `#`/`b`,音质常见值:
  `maj` `min` `maj7` `min7` `7` `dim` `aug` `sus2` `sus4` `hdim7`,无和弦为 `N`。
- `chords[].confidence`:可选。`"conflict"` 表示 ensemble 交叉验证中两个独立引擎
  对该时段分歧(仅 maj/min 混淆不算冲突),LLM 分析时必须降低确信度并明示用户。
- `ensemble`(可选,`02_format.py` 透传):`{engines, agreement, conflict_seconds}`。
  `agreement` 为两个引擎按时长加权的一致率。**解读基准**:
  - ≥ 0.85:整体可信,conflict 段落单独提示即可
  - 0.65–0.85:大体可信,分析结论避免"确定/必然"措辞,conflict 段落必须标注
  - < 0.65:识别质量差(常见于爵士、电子、纯打击乐),建议人工核对或更换音频源
- `chords[].section`:可选。结构分析模型(01b)给出的段落标签
  (intro/verse/chorus/bridge/outro 等),按和弦起始时间归属。
- `chords[].bass_pc`:可选。低音 stem 在该和弦区间的主导音级(0-11),
  用于转位判定;`label` 里出现 `/X` 表示已确认的转位。
- `chords[].bass_share`:可选。该主导低音音级占整段低音时长的比例(0..1)。
  **`/X` 只有在 `bass_share ≥ 0.5` 时才写入 label**——密集低音线里的经过音
  也会成为"最长音级",不加这个闸门会凭空造出大量假转位。
- **斜杠低音的拼写规则**:按和弦音级拼写,不是直接取等音名。例如 `C#:maj/F`
  应写作 `C#:maj/E#`(C# 大三和弦的三音是 E#)。`harmony.spell_interval()`
  负责这一步;拼不出常规音名(需三升/三降)时才退回等音名。
- `chords[].key_context`:可选。该和弦所处的段落局部调性(拼写依据)。
- `bar` / `beat`:小节号与拍位(来自 01b 的下拍对齐);无结构数据时为 null。
- `chords[].meter`:可选的 `[分子, 分母]`，以该和弦起音所在小节为准。
- `structure`(可选):`{engine, bpm, meter, downbeats, segments}`。
  `meter` 保留首个拍号的分子供旧工具读取。优先用 `meter_map` 的
  `{bar,time,numerator,denominator,source}` 读取每次拍号变化；`bar`
  从首个下拍起算；`time` 是原录音秒数。`source` 区分 `beat_tracking`、
  `activation_decode` 和 `manual`。`meter_review` 保留不确定的小节。
  `segments[].key` / `key_confidence` / `key_source` / `key_candidates` 为段落局部调性。
  `key_source` 取值:`estimated`(本段独立判定)、`stable`(与相邻段同调,
  防止关系调摇摆)、`inherited`(段太短/证据不足,沿用上一可信段)。
  **乐段划分以此为准,engine 非 allin1 时无段落标签。**
- `song.key`: **时长加权的摘要,不是分析单位**。分析必须以
  `structure.segments[].key`(乐段级)为起点;`key_by_section` 给出各调的
  累计时长。`key_ambiguous: true` 表示前两名分差过小。
  段级 key 也可能是平均值——用 `06_local_keys.py` 的覆盖率缺口核验。
- `song.key_candidates` / `segments[].key_candidates`:调性候选。`score` 为
  `0.55×Krumhansl 相关 + 0.45×调内覆盖率 + 终止音证据`,同时给出
  `diatonic`(和弦音落在该调内的时长加权比例)与 `tonic_evidence`
  (旋律乐句终止音落在主音的比例)。
  `song.key_ambiguous: true` 表示前两名分差过小,应当视为不确定并引用候选。
  `song.modulations`:全曲出现的所有调性。
- `song.key_changes`:段界转调候选，按时间排列。每项含 `time`、`from`、`to`、
  `evidence_end`、`chords` 和 `margin`（候选调相对原调的段内评分差）。
  边界来自乐段模型。段内短暂离调或覆盖率缺口见 `localkeys-v1`。
- `voices`(可选):`{melody_source, melody_notes, melody_pitch_class_profile,
  melody_phrase_endings, bass_notes, bass_inversions}`。
  完整结构见下节的 `voices-v1`。
- `quality`(可选):`{engine, vocabulary, vocabulary_mode, upgraded, total}`。engine 为
  `template-chroma` 表示离线模板推断;若接入神经大词汇模型则为对应引擎名。
  `chords[].quality_source` / `quality_margin` 标记被升级的和弦及其证据强度。
  `vocabulary_mode: extended` 时语汇含 9/11/13 与变化音(7b9/7#9/7#11/7b13/7b5/7#5/
  maj7#11/add9/6/9/7sus4),但**只允许从七和弦/六和弦基础上升级**,三和弦不会
  直接跳到 add9/6/9(评测里会掉分)。
- `stats.chord_histogram`:按出现时长(秒)加权的和弦统计,四舍五入到 0.1s。

## voices-v1 (`<name>.voices.json`)

```json
{
  "schema": "voices-v1",
  "stem_model": "htdemucs",
  "melody": {
    "source": "vocals",
    "notes": [{"start": 1.2, "end": 1.7, "midi": 69, "name": "A4"}],
    "pitch_class_profile": {"A": 42.1},
    "phrase_endings": [{"time": 12.4, "name": "A", "midi": 69}],
    "key_candidates": [{"key": "A major", "score": 0.81}]
  },
  "bass": {
    "source": "bass",
    "method": "basic-pitch",
    "notes": [{"start": 0.5, "end": 0.68, "midi": 38, "name": "D2",
               "amp": 0.71, "octave_fix": -12,
               "octave_fix_reason": "subharmonic"}],
    "raw_notes": 1544,
    "octave_folded": 38,
    "register_dropped": 0,
    "subharmonic_fixes": 16,
    "register": {"1": 63.0, "2": 133.9, "3": 32.5},
    "chroma_agreement": 0.799,
    "crest": 1.69
  }
}
```

低音层字段(bass.py):

| Field | Meaning |
|---|---|
| `method` | `basic-pitch`(主路径)/ `pyin`(退化路径)/ `basic-pitch (cached)` |
| `raw_notes` | 清理前的原始音符数(用于衡量清理强度) |
| `octave_folded` | 被折回 [C1, G3] 音域的音数 |
| `register_dropped` | 折回后仍越界、被丢弃的音数(通常是高次谐波伪音) |
| `subharmonic_fixes` | 因 f0/2 强于 f0 而降低一个八度的音数(音级不变) |
| `register` | 各八度累计时长(秒),用于确认低音真的在低音区 |
| `chroma_agreement` | 音符音级分布 vs 音频 chroma 的余弦一致性(0..1),自检指标,不是精度 |
| `crest` | 包络峰值/中位数,判断是否为拨弦型乐器 |

约定:

- `notes` 已单声部化(不重叠)并按 `start` 排序;这是转位判定的唯一依据。
- `octave_fix` 记录被移动的半音数,`octave_fix_reason` 说明原因
  (`subharmonic` 或音域折返)。音级(音高类)在 `subharmonic` 修复中不变,
  因此不影响转位结论。
- `chroma_agreement` 只用于**比较同一段音频上不同提取方法**的可信度,
  不能当成 mir_eval 精度分数。低于 0.6 时应在分析报告中提示低音线索可能不可靠。

## localkeys-v1 (`<name>.localkeys.md` / `.json`)

`06_local_keys.py` 的输出,用于回答"段级 key 在这里还成立吗、段内有没有离调"。

```json
{
  "schema": "localkeys-v1",
  "window": 10.0, "hop": 4.0, "threshold": 0.8,
  "breaks": [
    {"start": 128.0, "end": 154.0, "section": "chorus",
     "section_key": "Bb major", "coverage": 0.28,
     "worst_start": 136.0, "worst_coverage": 0.28,
     "alt_key": "A major", "alt_coverage": 0.99,
     "gain": 0.71, "relation": "departure", "alt_reliable": true}
  ],
  "events": [
    {"time": 64.3, "section": "chorus", "section_key": "A major",
     "degree": "VI", "target_key": "F# minor", "strength": "strong",
     "back_to_tonic": 1.6, "kind": "tonicization", "in_break": false}
  ]
}
```

字段约定:

| Field | Meaning |
|---|---|
| `breaks[].coverage` | 段级 key 在该区间的最差窗口覆盖率(和弦音落在调内的时长比例) |
| `breaks[].worst_start` | 覆盖率最低的窗口起点,比区间端点更接近真实转折 |
| `breaks[].relation` | `departure`(音集不同,真的换调)/ `relative`(相对大小调,同音集,不算换调) |
| `breaks[].alt_reliable` | 替代调的覆盖率是否也 ≥ threshold;为 false 时表示"过渡/半音段落,无稳定主音" |
| `events[].degree` | 目标相对**段级** key 的级数(V/vi 的目标记作 VI) |
| `events[].strength` | `strong` = 属七或该级本应小三/减三却出现大三(副属);`weak` 需结合上下文 |
| `events[].back_to_tonic` | 目标之后第一次回到段级主音根音的秒数,用于区分离调与转调 |
| `events[].kind` | `tonicization`(≤4s 回主音)/ `prolonged` / `modulation`(与下一段 key 一致) |
| `events[].in_break` | 该事件落在覆盖率缺口内,段级 key 已失效,需对照 `local_hint` 读 |

**解读规则**:`breaks` 只说明"段级 key 在这里解释不了和弦",不直接等于转调;
`relation: relative` 表示音集相同(相对大小调),合唱/听感层面可能切换了重心,
但和弦数据无法判定,不要写成"转调"。`events` 的级数一律相对段级 key,
不要把 `in_break` 事件的级数当成局部调的级数。

## materials-v1 (`<name>.materials.md` / `.json`)

`07_sections.py` 的输出:用主旋律 + 和弦给乐段编材料号,再和模型标签对照。

```json
{
  "schema": "materials-v1", "threshold": 0.8,
  "segments": [
    {"index": 2, "start": 56.5, "end": 81.6, "label": "chorus", "material": "C",
     "key": "A major",
     "melody": {"sung": 12.4, "mean_note": "A4", "slope_per_10s": -3.2,
                "phrases": 3, "phrase_up": 2, "phrase_down": 1,
                "contour": [16 floats]},
     "similar_to": null, "similarity": null,
     "degree_profile": [12 floats],
     "end_chord": "C:min", "end_degree": "♭III"}
  ],
  "materials": [{"id": "C", "members": [2, 5, 9]}],
  "pre_chorus_candidates": [
    {"index": 3, "start": 81.6, "end": 115.1, "duration": 33.5,
     "end_chord": "F:7", "end_degree": "V", "material": "D",
     "next": 115.1, "strength": "weak"}
  ]
}
```

| Field | Meaning |
|---|---|
| `material` | 材料号 A/B/C…;`-` 表示旋律不足(纯器乐/静音),不参与聚类 |
| `melody.contour` | 16 点等时重采样、去均值归一化后的旋律轮廓——"旋律方向"的量化形式 |
| `melody.slope_per_10s` | 线性回归走向(半音/10 秒);`sung < 6s` 时不可靠 |
| `melody.phrase_up/down` | 乐句首尾差 ≥2 半音的上行/下行乐句数 |
| `similarity` | 与同材料参照段的综合相似度 = 0.45×轮廓 + 0.30×音级分布 + 0.25×和弦级数 |
| `transposition` | 相对参照段的移调(半音);**正数表示本段更高**。副歌升 key 会在这里出现 `+1` |
| `end_degree` | 收束和弦相对段级 key 的级数,用于判断半终止/前副歌 |
| `pre_chorus_candidates[].strength` | `strong` = 短于副歌中位数 75%;`weak` = 长度与副歌相当,更像 verse 尾段 |

**解读规则**:
- **标签 ≠ 材料**。交叉表里 `chorus` 可能对应 2–3 个材料,`outro` 可能复用 `chorus`
  的材料;说"副歌回来了"之前先看材料号。
- 轮廓相似度是主力:实测同一副歌 0.96–0.99,不同材料之间可以到负值;而音级分布在
  同曲不同段普遍 0.85+,单独用没有分辨力。
- 旋律来自 pyin,八度错误会污染轮廓。单段低分只作为线索,不要当成"不是同一材料"的证明。
- 没有独立前副歌时报告"无",不要把一个收在 V 的满长度 verse 写成 Pre-Chorus。

## score-v1（`<name>.score.json` + MusicXML/MIDI）

`08_score.py` 把音符落到小节网格上。**这不是"转写精度"的声明**,而是把已有证据
整理成可演奏/可核对的谱。

| 文件 | 内容 |
|---|---|
| `<name>.lead.musicxml` | 主旋律 + 和弦符号 + 段落排练号 + 调性变化(功能谱) |
| `<name>.score.musicxml` | 主旋律 + 低音 + **由和弦符号生成**的和声声部 |
| `<name>.score.mid` | 带 tempo map / 拍号的 MIDI(可导入 DAW) |
| `<name>.score.json` | `{bars, meter, quantization, parts, checks, files}` |

`checks` 是谱面自检,不是精度指标:

| Field | Meaning |
|---|---|
| `grid_start_sec` | 网格第一个下拍;之前的音频不记谱 |
| `melody_used / dropped` | 进入谱面的旋律音数 / 被量化或重叠合并掉的音数 |
| `melody_octave_fixed` | 被八度连续性修正的音数(review 页标红) |
| `bass_octave_fixed` | 低音层不做连续性修正(已在 bass.py 做过谐波复核),正常应为 0 |
| `measures_uniform` | 所有小节是否等长;false 表示导出后可能错位,应视为失败 |

约定:

- 网格来自 `struct.json` 的 `downbeats` + `tempo_curve`(不是 `chords.json` 里的数量)。
- 量化到 16 分音符(`quantization: "1/16 note (4/quarter)"`);跨小节音自动拆分并加连音线。
- **谱从第一个下拍开始**;之前的音频不记谱。`La priere` 的第一个下拍在 6.28s,所以谱从 6.28s 起。
- 旋律被折返到 C3–C6 并做八度连续性修正;被修正的音在 review 页标红。
- 和声声部是**由和弦符号生成**的(声部名 `Harmony (generated from symbols)`),
  不是从音频里听出来的——不要把它当转写结果引用。
- 鼓、钢琴 voicing、演奏技法没有转写;需要这些要换模型(见 README 的 roadmap)。

## 人工核对页（`<name>.review.html`）

单文件 HTML/SVG,无依赖。五层并排:段落带(标签·材料·调)、鼓 onset(参考,非音符)、
和弦轨(冲突橙色)、旋律 piano-roll(八度修正红色)、低音 roll;下方是乐段表。
用于人工抽查,也是"AI 错了人还能看"的兜底。

## 跟随播放页（`<name>.player.html`）

播放原曲,谱面跟着走。不依赖 MusicXML 渲染库,直接用 `chords.json` / `voices.json`
的音符画简化五线谱:

- 五线谱线、小节/拍点、加线;上方和弦符号与段落带;
- **按段落调号**:每个音用"它所在乐段"的调号拼写;段内换调(取 `06_local_keys.py`
  的可靠缺口)也会切开,调号符号画在每次换调处;只有调外音才单独标升降号
  (实测把 818 个降到 52 个);
- 段落带第二行是调式,段内换调显示为 `Bb major → A major`,左侧色条按调性区分;
- **只画散点**(音高 + 出现时刻),不画符干/符尾/时值线:转写出的音符长度
  不足以判定时值,画节奏等于假装知道;横向间距即节奏。悬停给出测得秒数;
- 点有白色描边,与谱线分离;
- 音符按**秒**定位,所以与音频严格同步(不使用量化后的位置);
- 红色播放头、当前音/和弦高亮、视口自动跟随;点击谱面跳转,空格播放/暂停;
- 音频为 `out/audio/<name>.m4a`(96k 单声道,ffmpeg 生成)。

**这是可读谱,不是排版成品**:符杠未连、休止符省略、音符来自识别结果。
需要正式谱面时用 `.lead.musicxml` / `.score.musicxml`。

## eval-set-v1（`out/eval/<dataset>.<tag>.eval.json`）

`12_eval_set.py` 的外部评测结果。**这不是自洽校验**:参考标注来自数据集。

| Field | Meaning |
|---|---|
| `dataset` | 数据集名(`pop909`) |
| `refine` | `none`(原始识别)/ `basic` / `extended`(质量层) |
| `limit_seconds` | 每首取前 N 秒(控制运行时间) |
| `synthesized_audio` | 音频是否由 MIDI 合成(true 时只能当回归基线,不是真实录音精度) |
| `songs[]` | 每首的 root/majmin/mirex/sevenths/triads/bass |
| `aggregate` | 各指标均值 |

解读:POP909 用 MIDI 合成音频,音色与真实录音不同;它验证的是**链路与相对改进**,
不是绝对精度。改动前后跑同一组歌、同一 `limit`,`aggregate` 才有可比性。

当前基线(3 首 × 90s,madmom 双引擎):

| refine | root | majmin | mirex | sevenths |
|---|---|---|---|---|
| none | 0.919 | 0.920 | 0.886 | 0.880 |
| basic | 0.919 | 0.920 | **0.907** | 0.877 |
| extended | 0.919 | 0.920 | **0.907** | 0.871 |

扩展语汇在流行三和弦上没有拖低 mirex(与 basic 持平),sevenths 低 0.6 个百分点;
在有七音/九音证据的爵士和声上才有意义,需要时用 `--extended-harmony` 显式开启。

## 衍生文件

| File | Content |
|---|---|
| `<name>.chords.json` | standard chords-v1 (authoritative) |
| `<name>.struct.json` | structure model raw output (segments/beats/BPM/meter/tempo curve) |
| `<name>.voices.json` | melody notes + pitch-class profile + phrase endings + bass notes |
| `<name>.quality.json` | offline quality refinement (template; skipped when BTC is active) |
| `<name>.transcription.json` | `transcription-v1` note candidates and MIDI events per stem |
| `<name>.midi`, `<name>.<stem>.midi` | transcription MIDI (combined + per stem) |
| `<name>.transcribed.musicxml` / `.transcribed.mscz` | editable pitched-transcription draft / optional native MuseScore project |
| `<name>.lab` | MIREX .lab time tags (Sonic Visualiser, mir_eval) |
| `<name>.map.md`, `<name>.localkeys.md`, `<name>.materials.md` | Standalone reports; the full pipeline combines their content in `.analysis.md` |
| `<name>.lead.musicxml` / `.score.musicxml` | lead sheet / three-part skeleton (melody + bass + generated harmony) |
| `<name>.lead.pdf`, `<name>.score.pdf`, `<name>.transcribed.pdf` | Printable views of the corresponding MusicXML scores |
| `<name>.score.mid` | tempo-mapped MIDI (bar-aligned, importable into a DAW) |
| `<name>.review.html` | Standalone note and drum review page |
| `<name>.player.html` | Audio-following score with an expandable note and drum overview |
| `audio/<name>.m4a` | 96k mono preview used by the player (generated with ffmpeg) |
| `index.html` | **bundle**: per-track cards, score checks and links to every artifact |
| `<name>.chords.eval.json` | evaluation scores vs a reference annotation (05_eval.py) |
| `out/eval/<dataset>.<tag>.eval.json` | **external dataset evaluation** (12_eval_set.py; POP909 adapter) |
| `<name>.analysis.md` | Combined report with meter and key changes, harmonic map, local key audit, and section materials |

`transcription-v1` retains `engine`, `stems`, `notes`, and `midi`. `profile` selects
the standard four-source analysis or the detailed profile with guitar and piano
candidates. `status` is `review-draft` or `mix-only-draft`. `separations` maps model
names to `separation-v1` manifests relative to the output directory. A manifest
identifies the source by SHA-256 and gives every stem the same start, sample rate,
channel count, and frame count. `candidates` stores pre-filter Basic Pitch events.
`notes` contains the processed events exported to MIDI. Both use seconds relative
to the original recording and optional `pitch_bends` in thirds of a semitone.
`stems.<name>.note_source` is `voices` for reused bass events or `basic-pitch` for a fresh
inference. Track and separation failures are recorded in the same report.
New `midi` paths in the report and its stem records are relative to the report directory.

## score-analysis-v1（`<name>.score-analysis.json`）

- `source` 记录谱面文件路径及 SHA-256。`format` 标明事件谱、MIDI、MusicXML 或 MuseScore。
- `parts[].events` 以 `measure` 和 `start_q` 定位。`offset_q` 为小节内位置，`duration_q`
  为时长。带 `_q` 的值是四分音符单位的有理数字符串，例如 `"1/3"`。
- `midi` 为可用于音级分析的实音。`heads[].written_midi` 记录谱面记写音高。
  鼓件通过 `drum_midi` 或音头上的同名字段保存。
  谱面可提供 TAB 弦品、延音类型、连音组、装饰音和拼写。紧凑事件谱保留原始奏法字段。
- `measures` 和 `markers` 记录可用的拍号、速度、调号及谱面文字。`parts[].summary`
  提供音域、音级计数、休止和每小节事件数。需要用真实秒数对齐录音时应再结合音频拍点。

## 谱面复核与作曲分析

- `<name>.alignment.json` (`score-alignment-v1`) 记录每次演奏小节的 `measure`、
  `occurrence`、原谱四分音符位置 `score_start_q`、演奏位置 `start_q` 与录音秒数。
  `beat_anchors` 按拍号给出拍位映射。锚点 `q` 一律使用演奏顺序，含反复的版本中同一谱面
  小节可以对应多个 `start_q`。路径相似度是声学特征统计。
- `<name>.composition.json` (`composition-analysis-v1`) 的 `harmony_windows` 保留和声来源、
  发声音高及对应的 `(part, event)`。古典、爵士和现代分析共用这些位置。候选标签应由
  谱面与录音证据交叉核对。`voice_motion`、`pairwise_voice_leading`、`motives` 和 `texture`
  记录旋律、织体及声部证据。
- `score-edits-v1` 使用原始谱面 `source_sha256`，以 `(part, event)` 保存修订后的 `midi`。
  复核页支持同一事件中音高的改动。保存修订 JSON 后可从原始谱面重放。

## LLM 分析约定

- 分析/回答一律基于 `chords` 数组,按 `start` 升序。
- **调性以乐段为单位,全曲 `song.key` 只是时长摘要**。报告不要用"这首歌是 X 调"
  开头;先逐段定主音,再说每段如何偏离。段级 key 也可能是两个调的平均值——
  用 `<name>.localkeys.md` 的覆盖率缺口核验,`key_source: stable` 是继承值,
  不是本段独立判定。
- **离调(tonicization)与转调(modulation)要分开说**:短时把某级当主音、随后
  回到段级主音是离调;主音持续并进入下一段才是转调。给出方向(向 vi、向 III…)
  和持续时间。`localkeys` 的 `degree` 一律相对段级 key,不要混用局部调的级数。
- **乐段划分必须来自 `structure.segments`(结构分析模型输出),禁止靠和弦走势猜乐段**;
  若 `structure` 缺失或 `engine` 为 `madmom-beats`,明确说明"无段落标签,以下分段为
  依据和声变化的推测"并在报告开头标注。段内和声归纳才属于 LLM 的工作。
- **准确性优先于完整性**:识别层给出的和弦是"证据"而非"真相"。与音乐常识冲突时
  (如某和弦与前后文毫无功能联系),明确说"此处识别可能有误",不要强行解释。
- `confidence: "conflict"` 的和弦,引用时必须附带"两引擎分歧"提示。
- 报告应包含:逐段调性、段内离调方向、进行模式(如 4536251、卡农进行)、
  段落和声对比、转调点、终止式、节奏与和声密度;末尾附"低置信度段落清单"。
- 引用具体和弦时附带时间戳,如 `2:35 (155.0s) A:min → D:7`。
