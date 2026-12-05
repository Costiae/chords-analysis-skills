#!/usr/bin/env python3
"""Step 5: 把一首/多首曲子的全部产物汇总成一个入口页(out/index.html)。

为什么需要
----------
管线会产出十几份文件,人和 AI 都容易找不到该看哪个。这个页面只做索引:

  先看什么   -> .review.html(核对页)
  要演奏     -> .lead.musicxml / .score.musicxml / .score.mid
  要修扒谱   -> .transcribed.musicxml / .transcribed.mscz
  要分析     -> .analysis.md / .map.md / .localkeys.md / .materials.md
  要数据     -> .chords.json / .voices.json / .transcription.json

不重新计算任何东西,只读已有 JSON 做摘要,所以不会影响任何准确度指标。

用法:
  python 10_bundle.py --outdir out
  python 10_bundle.py --outdir out --title "我的分析集"
"""
import argparse
import html
import json
import sys
from pathlib import Path
from urllib.parse import quote

from i18n import add_language_argument, language_for, translator

# Suffix, English and Chinese label/description pairs, priority.
ARTIFACTS = [
    ("player.html", ("Audio-following Player", "跟随播放"),
     ("Play the recording with chords on the timeline", "原曲与和弦随时间轴播放"), 1),
    ("review.html", ("Review Overview", "核对页"),
     ("Compare sections, chords, melody, bass, and drum onsets", "段落/和弦/旋律/低音/鼓点并排"), 1),
    ("balance-separation-review.html", ("Mix and Separator Comparison", "响度与分轨对比"),
     ("Compare MIDI balance and alternate separators on the same excerpt", "试听 MIDI 响度校准和不同分轨模型"), 1),
    ("lead.musicxml", ("Lead Sheet", "功能谱"),
     ("Melody, chord symbols, and section marks", "旋律 + 和弦符号 + 段落标记"), 1),
    ("score.musicxml", ("Harmony Review Score", "和声分析示意谱"),
     ("Melody and bass candidates, plus generated harmony", "旋律与低音候选、生成和声"), 2),
    ("score.mid", ("Tempo-mapped MIDI", "带速度表的 MIDI"),
     ("Bar-aligned file for a DAW", "可导入 DAW,小节对齐"), 1),
    ("transcribed.musicxml", ("Transcription Draft", "转写草稿"),
     ("Editable notes estimated from the recording", "可编辑的原音转写音符"), 1),
    ("performance.mid", ("Performance MIDI", "原时值 MIDI"),
     ("Recording-aligned notes for review and editing in a DAW", "录音时轴上的转写，可在 DAW 核对和修订"), 1),
    ("transcribed.mscz", ("Transcription Project (MuseScore)", "转写工程 (MuseScore)"),
     ("Native editable MSCZ project", "原生 MSCZ，可在 MuseScore 中改谱"), 1),
    ("piano.musicxml", ("Piano Transcription Score", "钢琴转写谱"),
     ("Piano estimate engraved on a grand staff by pitch", "整段录音的钢琴转写，上下谱表按音区排版"), 1),
    ("piano.mid", ("Piano Transcription MIDI", "钢琴转写 MIDI"),
     ("Candidate note attacks, releases, and pedal", "候选音符的原始起止时间和踏板"), 1),
    ("piano-preview.mp3", ("Piano MIDI Preview", "钢琴转写试听"),
     ("Playback with the original MIDI timing", "按 MIDI 时间直接回放"), 1),
    ("analysis.md", ("Analysis Report", "分析报告"),
     ("Keys, tonicizations, material, and bass", "调性/离调/材料/低音"), 2),
    ("map.md", ("Harmony Map", "和声地图"),
     ("Measure grid, Roman numerals, and recurring progressions", "小节网格 + 级数 + n-gram"), 2),
    ("localkeys.md", ("Local Key Audit", "段内调性核验"),
     ("Coverage gaps and tonicization targets", "覆盖率缺口 + 离调方向"), 2),
    ("materials.md", ("Section Material", "乐段材料"),
     ("Melody contour clusters and section labels", "旋律轮廓聚类 + 标签对照"), 2),
    ("chords.json", ("Chord Data", "标准数据"),
     ("Canonical chords-v1 data", "chords-v1(权威)"), 3),
    ("voices.json", ("Stem Candidate Data", "分轨候选数据"),
     ("Melody and bass candidates with diagnostics", "模型推定的旋律、低音与诊断"), 3),
    ("instrumentation.json", ("Instrumentation and Routing", "配器与分轨路由"),
     ("Instrument-family evidence and selected separation route", "按时间记录的乐器族证据及分轨选择"), 3),
    ("transcription.json", ("Transcription Events", "转写事件"),
     ("Candidate notes and MIDI paths", "候选音符与 MIDI 路径"), 3),
    ("rhythm.struct.json", ("Rhythm Refinement Audit", "节奏吸附记录"),
     ("Shared beats, triplet slots, and note-level edits", "共享拍点、三连音位置和逐音改动"), 3),
    ("mix-balance.json", ("MIDI Mix Balance", "MIDI 响度校准"),
     ("Stem loudness measurements and MIDI channel levels", "分轨响度测量与 MIDI 通道音量"), 3),
    ("score-analysis.json", ("Score Data", "谱面数值化"),
     ("Notes, durations, and notation by measure and part", "按小节和声部的音符、时值与记谱信息"), 3),
    ("composition.json", ("Composition Data", "作曲分析数据"),
     ("Classical, jazz, and modern harmony observations", "古典、爵士与现代和声的谱面证据"), 3),
    ("score-review.html", ("Composition Review", "作曲分析与复核"),
     ("Inspect observations by measure and revise pitches", "分小节查看观察项和修订音高"), 2),
    ("band-evidence.json", ("Band Arrangement Evidence", "乐队编配素材"),
     ("Harmony, beat, and stem candidates", "和声、节拍与分轨候选"), 3),
    ("midi", ("Basic Pitch MIDI", "Basic Pitch 转写 MIDI"),
     ("Unquantized candidate notes", "未量化候选音符"), 3),
    ("lab", ("MIREX .lab", "MIREX .lab"),
     ("Time-aligned chord labels", "和弦时间标签"), 3),
    ("score.json", ("Score Checks", "谱面自检"),
     ("Measure, quantization, and omission counts", "小节/量化/丢弃统计"), 3),
]


def esc(s):
    return html.escape(str(s), quote=True)


def load(p):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def contains_marker(path, marker):
    return path.is_file() and marker in path.read_text(encoding="utf-8", errors="replace")


def collect(outdir: Path, *, lang=None):
    tr = translator(lang)
    tracks = []
    for chords_path in sorted(outdir.glob("*.chords.json")):
        name = chords_path.name.replace(".chords.json", "")
        doc = load(chords_path)
        song = doc.get("song") or {}
        ch = doc.get("chords") or []
        st = doc.get("structure") or {}
        score = load(outdir / f"{name}.score.json")
        score_checks = score.get("checks") or {}
        mats = load(outdir / f"{name}.materials.json")
        loc = load(outdir / f"{name}.localkeys.json")

        inv = len([c for c in ch if "/" in c.get("label", "")])
        non_n = len([c for c in ch if c.get("label") != "N"])
        segs = st.get("segments") or []
        kbs = song.get("key_by_section") or []
        combined = contains_marker(outdir / f"{name}.analysis.md", "<!-- chords-analysis:combined-report -->")
        has_review = contains_marker(outdir / f"{name}.player.html", '<details class="review">')
        piano = outdir / f"{name}.piano.mid"
        has_voices = bool(doc.get("voices"))
        transcription = doc.get("transcription") or {}
        stem_candidates = (transcription.get("stems") or {}).keys() - {"mix"}
        files = []
        for suffix, labels, descriptions, prio in ARTIFACTS:
            label, desc = tr(*labels), tr(*descriptions)
            p = outdir / f"{name}.{suffix}"
            if not p.is_file():
                continue
            if ((combined and suffix in ("map.md", "localkeys.md", "materials.md"))
                    or (has_review and suffix == "review.html")
                    or (suffix == "lead.musicxml" and score_checks.get("melody_used") == 0)
                    or (piano.is_file() and suffix == "piano-preview.mp3")
                    or (suffix == "voices.json" and not has_voices)
                    or (suffix in ("transcribed.musicxml", "transcribed.mscz", "transcription.json", "midi")
                        and not transcription)):
                continue
            if stem_candidates and suffix in ("transcribed.musicxml", "transcribed.mscz"):
                label = tr("Stem Candidate Score", "模型分轨候选谱") if suffix == "transcribed.musicxml" else tr("Stem Candidate Project", "模型分轨候选工程")
                desc = tr("Engraved from model candidates. Check the instrument assignments.", "按模型候选输出排谱，配器待核对")
            if suffix == "lead.musicxml" and (score_checks.get("melody_source") or "").startswith("transcription-"):
                desc = tr("Melody candidate from transcribed notes, with chord symbols", "转写音符提取的旋律候选及和弦标记")
            if suffix == "score.musicxml" and not has_voices and not score_checks.get("melody_used"):
                desc = tr("Harmony generated from chord symbols", "由和弦符号生成的和声示意")
            entry = {"suffix": suffix, "label": label, "desc": desc, "prio": prio, "name": p.name}
            if p.suffix == ".musicxml":
                pdf = p.with_suffix(".pdf")
                sheet = p.with_suffix(".sheet.html")
                stamp = p.stat().st_mtime_ns
                if sheet.is_file() and sheet.stat().st_mtime_ns >= stamp:
                    entry.update(name=sheet.name, label=f"{label} · " + tr("Staff View", "五线谱"),
                                 secondary=p.name, secondary_label=tr("Edit MusicXML", "编辑 MusicXML"))
                    if pdf.is_file() and pdf.stat().st_mtime_ns >= stamp:
                        entry["pdf"] = pdf.name
                elif pdf.is_file() and pdf.stat().st_mtime_ns >= stamp:
                    entry.update(name=pdf.name, label=f"{label} · PDF",
                                 secondary=p.name, secondary_label=tr("Edit MusicXML", "编辑 MusicXML"))
            elif suffix == "player.html" and has_review:
                desc = (tr("Review chord conflicts, candidate notes, and drum onsets on the same page",
                           "同页查看和弦冲突、音符和鼓点候选") if has_voices
                        else tr("Follow chords, meter, and sections during playback", "随原曲查看和弦、拍号和段落"))
                entry.update(label=tr("Player and Review", "跟随播放与核对"), desc=desc)
            elif suffix == "analysis.md" and combined:
                desc = tr("Meter, modulation, measure grid, and tonicization", "拍号、转调、小节和声和离调")
                if mats.get("materials"):
                    desc = tr("Meter, modulation, measure grid, tonicization, and section material",
                              "拍号、转调、小节和声、离调与乐段材料")
                entry.update(desc=desc)
            elif suffix == "piano.mid":
                preview = outdir / f"{name}.piano-preview.mp3"
                if preview.is_file():
                    entry.update(secondary=preview.name, secondary_label=tr("Play Piano MIDI", "听钢琴回放"))
            files.append(entry)
        tracks.append({
            "name": name,
            "title": song.get("title") or name,
            "duration": song.get("duration_sec"),
            "engine": song.get("engine"),
            "bpm": song.get("tempo_bpm") or st.get("bpm"),
            "meter": song.get("meter") or st.get("meter"),
            "meter_map": st.get("meter_map") or [],
            "key": song.get("key"),
            "ambiguous": song.get("key_ambiguous"),
            "key_by_section": kbs,
            "chords": non_n,
            "inversions": inv,
            "sections": len(segs),
            "bars": (score.get("checks") or {}).get("bars") or score.get("bars"),
            "checks": score.get("checks") or {},
            "materials": len(mats.get("materials") or []),
            "tonicizations": len(loc.get("events") or []),
            "gaps": len(loc.get("breaks") or []),
            "files": files,
        })
    return tracks


def render(tracks, title, outdir, *, lang=None):
    lang = language_for(lang)
    tr = translator(lang)
    title = title if title is not None else tr("Music Analysis · Output Index", "音乐分析 · 产物索引")

    def link(entry):
        primary = f'<a href="{esc(quote(entry["name"]))}">{esc(entry["label"])}</a>'
        if "pdf" in entry:
            primary += f' <a class="secondary" href="{esc(quote(entry["pdf"]))}">PDF</a>'
        if "secondary" not in entry:
            return primary
        secondary = f'<a class="secondary" href="{esc(quote(entry["secondary"]))}">{esc(entry["secondary_label"])}</a>'
        return f"{primary} {secondary}"

    cards = []
    for t in tracks:
        dur = t.get("duration")
        dur_txt = f"{int(dur)//60}:{int(dur)%60:02d}" if dur else "-"
        keys = " · ".join(f"{k['key']} {k['seconds']}s" for k in (t.get("key_by_section") or [])[:4])
        amb = f" <span class='warn'>{tr('ambiguous', '不明确')}</span>" if t.get("ambiguous") else ""
        checks = t.get("checks") or {}
        check_bits = []
        if checks:
            check_bits.append(tr("Measures {count}", "{count} 小节", count=checks.get("bars", "-")))
            if "measures_match_meter" in checks:
                check_bits.append(tr("Measure lengths match meter ✓", "小节时值符合拍号 ✓") if checks["measures_match_meter"]
                                  else tr("Check measure lengths ⚠", "小节时值需核对 ⚠"))
            elif checks.get("measures_uniform"):
                check_bits.append(tr("Uniform measure lengths ✓", "小节等长 ✓"))
            else:
                check_bits.append(tr("Uneven measure lengths ⚠", "小节不等长 ⚠"))
            if checks.get("melody_octave_fixed") is not None:
                check_bits.append(tr("Octave corrections {count}", "八度修正 {count}", count=checks["melody_octave_fixed"]))
        meters = " → ".join(f"{m['numerator']}/{m['denominator']}" for m in t.get("meter_map", []))
        if not meters and t.get("meter"):
            meters = f"{t['meter']}/4"
        timing = " · ".join(v for v in (f"{t['bpm']} BPM" if t.get("bpm") else "", meters) if v)
        stats = [
            (tr("Duration", "时长"), dur_txt),
            (tr("Tempo and meter", "速度与拍号"), timing or "-"),
            (tr("Chords", "和弦"), tr("{count} · Inversions {inversions}", "{count} 个 · 转位 {inversions}",
                           count=t["chords"], inversions=t["inversions"])),
            (tr("Structure", "结构"), tr("Sections {count}", "{count} 段", count=t["sections"])
             + (tr(" · Materials {count}", " · 材料 {count}", count=t["materials"]) if t["materials"] else "")),
            (tr("Tonicization", "离调"), tr("Events {events} · Gaps {gaps}", "{events} 事件 · 缺口 {gaps}",
                                 events=t["tonicizations"], gaps=t["gaps"])),
            (tr("Score", "谱面"), " · ".join(check_bits) if check_bits else "-"),
        ]
        stat_html = "".join(
            f"<div class='stat'><span>{esc(k)}</span><b>{esc(v)}</b></div>" for k, v in stats)
        prio = {}
        for f in t["files"]:
            prio.setdefault(f["prio"], []).append(f)
        blocks = []
        groups = ((1, tr("Scores and Playback", "直接看 / 直接演奏")),
                  (2, tr("Analysis", "分析")), (3, tr("Data Files", "数据文件")))
        for p, label in groups:
            if p not in prio:
                continue
            items = "".join(
                f"<li>{link(f)}<span class='desc'>{esc(f['desc'])}</span></li>"
                for f in sorted(prio[p], key=lambda x: x["suffix"]))
            if p == 3:
                blocks.append(f"<details class='group'><summary>{label}</summary><ul>{items}</ul></details>")
            else:
                blocks.append(f"<div class='group'><h3>{label}</h3><ul>{items}</ul></div>")
        cards.append(f"""
<section class="card">
  <h2>{esc(t['title'])}</h2>
  <p class="sub">{esc(t['engine'] or '?')} · {tr('Key summary', '调性摘要')} {esc(t['key'] or '-')}{amb}<br>
     {esc(keys)}</p>
  <div class="stats">{stat_html}</div>
  {''.join(blocks)}
</section>""")

    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{esc(title)}</title>
<style>
 body{{font-family:"Segoe UI","Microsoft YaHei",sans-serif;margin:24px;color:#263238;background:#fafafa}}
 h1{{font-size:20px;margin:0 0 6px}}
 .lead{{color:#546e7a;font-size:13px;line-height:1.7;margin-bottom:18px;max-width:900px}}
 .card{{background:#fff;border:1px solid #e0e0e0;border-radius:8px;padding:16px 18px;margin-bottom:16px}}
 .card h2{{font-size:16px;margin:0 0 4px}}
 .sub{{color:#607d8b;font-size:12px;margin:0 0 10px}}
 .warn{{color:#e65100;font-size:11px}}
 .stats{{display:flex;flex-wrap:wrap;gap:8px;margin:8px 0 12px}}
 .stat{{background:#f5f7f8;border-radius:6px;padding:6px 10px;font-size:12px;min-width:120px}}
 .stat span{{display:block;color:#546e7a;font-size:11px}}
 .stat b{{font-weight:600}}
 .group h3,.group summary{{font-size:13px;color:#374f5c;margin:14px 0 4px;font-weight:600}}
 .group summary{{cursor:pointer}}
 ul{{list-style:none;margin:0;padding:0}}
 li{{font-size:13px;line-height:1.5;padding:6px 0;border-bottom:1px solid #f2f2f2}}
 li a{{color:#125697;text-decoration:underline;text-underline-offset:.16em;font-weight:600}}
 li .secondary{{margin-left:10px;font-weight:400}}
 :focus-visible{{outline:2px solid #1565c0;outline-offset:2px}}
 li a:hover{{color:#0b4279}}
 .desc{{color:#526673;font-size:12px;margin-left:8px}}
 @media(max-width:600px){{
   body{{margin:12px}} .card{{padding:12px}}
   .desc{{display:block;margin-left:0;padding-top:2px}}
 }}
 .foot{{color:#90a4ae;font-size:11px;margin-top:8px}}
</style></head><body>
<h1>{esc(title)}</h1>
<div class="lead">
 {tr('Click a measure to seek. Switch between the recording and MIDI where available. Use the score links to open PDFs or edit MusicXML.', '点击五线谱的小节可定位。有对应音轨时可切换原曲与 MIDI，也可打开 PDF 或编辑 MusicXML。')}
</div>
{''.join(cards)}
<p class="foot">{tr('Generated by 10_bundle.py', '由 10_bundle.py 生成')}</p>
</body></html>"""


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="bundle all artifacts into out/index.html")
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--title")
    add_language_argument(ap)
    args = ap.parse_args()
    outdir = Path(args.outdir)
    tracks = collect(outdir, lang=args.lang)
    if not tracks:
        print(f"no *.chords.json under {outdir}", file=sys.stderr)
        sys.exit(1)
    page = render(tracks, args.title, outdir, lang=args.lang)
    out = outdir / "index.html"
    out.write_text(page, encoding="utf-8")
    print(f"[bundle] {len(tracks)} tracks -> {out}")


if __name__ == "__main__":
    main()
