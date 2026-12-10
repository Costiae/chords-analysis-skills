# 复杂谱面的出谱与验收规范

适用于转写谱、功能谱及乐队总谱。每种谱使用自己的记谱 MIDI。原曲试听用录音时间轴，记谱 MIDI 试听用谱面拍点，`*.performance.mid` 用于诊断录音时间轴上的转写。

## 先定音符和拍点，再排版

1. 用录音拍点确定弱起、第一完整小节、各段拍号、拍内分组和速度变化，再定位起音和收音。小节号、四分音符偏移和录音秒数都应可追查。弱起按实际时值写，第一完整小节的重拍对齐录音。记谱回放按拍点拟合分段速度，同一稳定速度区间共享速度事件。
2. 发现密集二度、同音连打、异常长尾或节奏突变时，先核对它们是共同起音、持续音叠入，还是独立的连击。以录音或对应分轨核对频点、起音及收音。有复用材料时，以同一乐器的局部拍点对齐两遍，按拍内比例比较起音和时值，必要时先归一移调。相似的部分互为旁证。保留有声学支持的变化、加花和重音。证据相互冲突时，保留原候选并记为待复核。
3. 证据支持改音高、起音、收音或乐器归属时，在原时值 MIDI 或生成它的事件层修正，记录改动前后及证据。从修订 MIDI 和同一份节拍、调性与段落数据重出记谱 MIDI、MusicXML、HTML 和 PDF。旋律声部从修订后的事件提取。
4. 只改排版时，保持同一份记谱 MIDI。将同音延音链合并为一个发声事件，核对实际音高、起音 tick 和收音 tick，包含同一事件的出现次数。纯排版前后 MIDI 文件哈希必须相同。另核对乐器、拍号、速度、调号、反复和踏板等项目的现有语义。

## 编排规则

| 场景 | 写法 | 怎么判定通过 |
| --- | --- | --- |
| 同时起音与密集和弦 | 跨谱表共享时间列。同声部中同起同止的音可共用符干。二度用错开的音头，临时记号分列，保留读得出每个音高的净空。优先按实际音群和声部走向选等音拼写。 | 点选合奏起音时，各谱表走带在同一拍点。错开的音头仍共享同一起音。合成样例第 2 小节首个五音和弦的五个音均保留。 |
| 钢琴的手与声部 | 一件钢琴用一组高低音谱表，按连续音型、音域和可演奏性分配左右手。一个手内有独立的持续音时，可用相反符干表示。音群穿越谱表时，可跨谱表共用符杠并保留逻辑声部。 | 钢琴仍是一件乐器。能顺着符杠找到音群，顺着符干找到持续音。单手指数和跨度用来定位疑点，已证实的五音和弦及现代音簇按其奏法保留。 |
| 音群、三连音与重音 | 按拍号及已确认的拍内分组连梁。常规 6/8 按 `3+3` 分组，混合拍按实际分组。三连音与直八分可以同拍共存，各自走自己的细分，只在共同起音位置对齐。切分重音单独标记。 | 合成样例第 1 小节首拍上方起音在 `0、1/3、2/3`，下方在 `0、1/2`。第 2 小节八分音符按 `3+3` 连梁，重音出现在第一个附点拍的第二个八分位置。偏移单位为四分音符。 |
| 持续音、真实休止与踏板 | 音符时值对应记谱 MIDI 的按键释放，踏板共鸣用踏板线表达。能清楚表达的同音持续优先用单个常规时值，跨拍或跨小节确有必要时用延音线。踏板用标准音乐字形和连续线表示，起始符号在开线钩左侧，换踏与松踏落在实际位置，换行时延续。 | 合成样例左手升 F（MIDI 54）从 `0` 到 `3`，一个附点二分音符、一次起音。踏板用 `CC64` 复核开、换、收，短促踏板符号可辨。录音中确认的休止按其节奏保留。 |
| 临时记号与局部宽度 | 随调号及小节内的音名、八度和先后顺序排必要的升、降、还原号。延音链续头沿用已确定的音高。密集拍点预留横向空间，空间不足时减少每行小节数。 | 放大可分辨同列的每个音头、临时记号和谱线上下的附加线。谱面按拍可读。PDF 打印比例下也无裁切、碰撞或被遮住的踏板标记。 |

## 复现与验收

从仓库根目录运行。两小节合成谱与其 MIDI 事件表分别定义，无需原曲、转写模型或第三方谱本。输出含 MusicXML、记谱 MIDI、可播放 HTML 和 PDF。命令先核对 **22 个**发声音符的音高和起止 tick，再渲染。可用 HTML 或 PDF 按上表逐项查看第 1、2 小节。

```sh
PY=.venv39/bin/python
SCRIPTS=skills/chords-analysis/scripts
"$PY" -W ignore "$SCRIPTS/engraving_fixture.py" out/engraving-check
PYTHONPATH="$SCRIPTS" "$PY" -W ignore -m unittest \
  test_transcription_score test_rhythm_snap test_score_analysis test_score_workbench
```

合成谱覆盖连梁、独立持续音和密集和弦。测试套件补查弱起、踏板、拍网、同音延音链和吸附。`check_score_midi` 的自动比较按 MIDI 分辨率核对发声音符及其重复次数。力度、踏板、乐器内部分配、拍点同原曲的听感、谱面碰撞均另验。已写入 MusicXML 的跨谱表音群由合成谱验证渲染。自动从录音推断交叉手和为持续音建立独立符干层须按此标准复核。

转写谱可用 `--independent-sustains` 试排钢琴或吉他的持续音。同一谱表每小节最多采用一次换声部，且至少省去两个音头。跨小节发声沿用已有声部归属。纯排版复查时，再加 `--reuse-notation-midi 现有.transcribed.mid`，从同一份原时值 MIDI 与拍网出谱。重新生成的音符、控制事件和轨道与旧记谱 MIDI 匹配后，沿用旧速度图及原 MIDI 文件。输出到单独目录可直接对照。

从修订 MIDI 重出转写谱和功能谱时，两条命令使用同一份 `--performance-midi` 和 `--struct`。将下例路径替换成同一录音的输入。这里从已经核对的 MIDI 出谱。需要再次复核动机起音或单轨钢琴收音时，转写入口分别支持 `--review-motifs` 和 `--release-reference`，应保存它们生成的修订 MIDI 与节拍数据，再交给功能谱入口。

```sh
TRACK=out/song
REVIEWED=out/review/song.performance.mid
TIMING=out/review/song.rhythm.struct.json
"$PY" -W ignore "$SCRIPTS/transcription_score.py" "$TRACK.transcription.json" \
  --performance-midi "$REVIEWED" --struct "$TIMING" --audio recording.flac \
  --outdir out/engraving-review --lang zh-CN
"$PY" -W ignore "$SCRIPTS/08_score.py" "$TRACK.chords.json" \
  --transcription "$TRACK.transcription.json" --performance-midi "$REVIEWED" \
  --struct "$TIMING" --audio recording.flac --outdir out/engraving-review --lang zh-CN
```

对真曲复查时，先核对文件配对。下例只读现有导出。第二个参数是记谱 MIDI 在谱面零点之前的填充时长，单位为四分音符。重导后应按该版本的弱起和导出位置填写。

```sh
PYTHONPATH="$SCRIPTS" "$PY" -W ignore - <<'PY'
from fractions import Fraction
from pathlib import Path
from performance_midi import check_score_midi

for base, padding in [
    ('out/pomi-karasu-pf/pomi - 烏 -pf-.transcribed', '5/3'),
    ('out/blu-swing-fabulous/release-trial/BLU-SWING - Fabulous.transcribed', '0'),
]:
    check_score_midi(Path(base + '.musicxml'), Path(base + '.mid'), Fraction(padding))
    print('PASS', base)
PY
```

| 真曲复查位置 | 核查项 |
| --- | --- |
| 《烏》弱起及第 17、18、34、53 小节 | 先从原曲与记谱 MIDI 试听的同一位置核查弱起、持续音和二度堆叠。第 34 小节单独定位左手升 F 的一个起音和三拍持续。第 18、53 小节的密集音按证据逐组复查。 |
| 《Fabulous》第 19–20 小节 | 看吉他真起音和延音线续头各有多少，再听同一拍的吉他、贝斯与鼓。确认纵向对齐和和声密度。 |

视觉验收检查 HTML 与最终 PDF 中的受影响系统及相邻换行处。试听从小节开头和一个拍内切分点各切换一次原曲和记谱 MIDI，核对定位及高亮。复核记录写下曲目版本、小节及拍内偏移、录音时间窗、音高与轨名、证据、改动前后、对齐校验结果，以及实际看过和听过的范围。

## 参考谱例

- 斯克里亚宾《第五钢琴奏鸣曲》印刷页 7 和 10，分别用于跨谱表连梁与混合拍号。[Eastman School of Music 早期谱本](https://urresearch.rochester.edu/fileDownloadForInstitutionalItem.action?itemFileId=167638&itemId=30959#page=7)
- 斯特拉文斯基《春之祭》排练号 13，用于重复脉冲、错位重音和纵向对齐。[IMSLP 早期管弦乐总谱](https://vmirror.imslp.org/files/imglnks/usimg/1/1a/IMSLP858822-PMLP179425-StravinskyRiteofSpring1921edition.pdf#page=9)
- MuseScore 的水平间距、多声部和拍号规则，用于时间列、符干以及按拍分组。[间距](https://handbook.musescore.org/formatting/score-size-and-spacing) · [多声部](https://handbook.musescore.org/basics/working-with-multiple-voices) · [拍号与分组](https://handbook.musescore.org/notation/rhythm-meter-and-measures/time-signatures)
