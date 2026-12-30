#!/usr/bin/env python3
"""Put playback, scores, analysis, and review into one local results page."""
import argparse
import html
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote

from i18n import add_language_argument, language_for, translator
from separation import source_id

# Suffix and English/Chinese label/description pairs.
ARTIFACTS = [
    ("player.html", ("Audio-following Player", "跟随播放"),
     ("Play the recording with chords on the timeline", "原曲与和弦随时间轴播放")),
    ("review.html", ("Review Overview", "核对页"),
     ("Compare sections, chords, melody, bass, and drum onsets", "段落/和弦/旋律/低音/鼓点并排")),
    ("separation-review.html", ("Stem Listening Comparison", "分轨试听对照"),
     ("Compare drum MIDI and alternate piano and guitar stems", "对照鼓组 MIDI 和不同的琴、吉他分轨")),
    ("balance-separation-review.html", ("Mix and Separator Comparison", "响度与分轨对比"),
     ("Compare MIDI balance and alternate separators on the same excerpt", "试听 MIDI 响度校准和不同分轨模型")),
    ("articulation-review.html", ("Articulation Listening Review", "时值试听对照"),
     ("Compare sustained vocals and guitar releases", "对照人声长音和吉他收尾")),
    ("lead.musicxml", ("Lead Sheet", "功能谱"),
     ("Melody, chord symbols, and section marks", "旋律 + 和弦符号 + 段落标记")),
    ("score.musicxml", ("Harmony Review Score", "和声分析示意谱"),
     ("Melody and bass candidates, plus generated harmony", "旋律与低音候选、生成和声")),
    ("score.mid", ("Tempo-mapped MIDI", "带速度表的 MIDI"),
     ("Bar-aligned file for a DAW", "可导入 DAW,小节对齐")),
    ("transcribed.musicxml", ("Transcription Draft", "转写草稿"),
     ("Editable notes estimated from the recording", "可编辑的原音转写音符")),
    ("drums.midi", ("Drum MIDI", "独立鼓组 MIDI"),
     ("Five drum classes on the recording timeline", "原录音时间轴上的五类鼓点")),
    ("performance.mid", ("Performance MIDI", "原时值 MIDI"),
     ("Recording-aligned notes for review and editing in a DAW", "录音时轴上的转写，可在 DAW 核对和修订")),
    ("transcribed.mscz", ("Transcription Project (MuseScore)", "转写工程 (MuseScore)"),
     ("Native editable MSCZ project", "原生 MSCZ，可在 MuseScore 中改谱")),
    ("piano.musicxml", ("Piano Transcription Score", "钢琴转写谱"),
     ("Piano estimate engraved on a grand staff by pitch", "整段录音的钢琴转写，上下谱表按音区排版")),
    ("piano.mid", ("Piano Transcription MIDI", "钢琴转写 MIDI"),
     ("Candidate note attacks, releases, and pedal", "候选音符的原始起止时间和踏板")),
    ("piano-preview.mp3", ("Piano MIDI Preview", "钢琴转写试听"),
     ("Playback with the original MIDI timing", "按 MIDI 时间直接回放")),
    ("analysis.md", ("Analysis Report", "分析报告"),
     ("Keys, tonicizations, material, and bass", "调性/离调/材料/低音")),
    ("map.md", ("Harmony Map", "和声地图"),
     ("Measure grid, Roman numerals, and recurring progressions", "小节网格 + 级数 + n-gram")),
    ("localkeys.md", ("Local Key Audit", "段内调性核验"),
     ("Coverage gaps and tonicization targets", "覆盖率缺口 + 离调方向")),
    ("materials.md", ("Section Material", "乐段材料"),
     ("Melody contour clusters and section labels", "旋律轮廓聚类 + 标签对照")),
    ("chords.json", ("Chord Data", "标准数据"),
     ("Canonical chords-v1 data", "chords-v1(权威)")),
    ("voices.json", ("Stem Candidate Data", "分轨候选数据"),
     ("Melody and bass candidates with diagnostics", "模型推定的旋律、低音与诊断")),
    ("instrumentation.json", ("Instrumentation and Routing", "配器与分轨路由"),
     ("Instrument-family evidence and selected separation route", "按时间记录的乐器族证据及分轨选择")),
    ("transcription.json", ("Transcription Events", "转写事件"),
     ("Candidate notes and MIDI paths", "候选音符与 MIDI 路径")),
    ("rhythm.struct.json", ("Rhythm Refinement Audit", "节奏吸附记录"),
     ("Shared beats, triplet slots, and note-level edits", "共享拍点、三连音位置和逐音改动")),
    ("mix-balance.json", ("MIDI Mix Balance", "MIDI 响度校准"),
     ("Stem loudness measurements and MIDI channel levels", "分轨响度测量与 MIDI 通道音量")),
    ("score-analysis.json", ("Score Data", "谱面数值化"),
     ("Notes, durations, and notation by measure and part", "按小节和声部的音符、时值与记谱信息")),
    ("composition.json", ("Composition Data", "作曲分析数据"),
     ("Classical, jazz, and modern harmony observations", "古典、爵士与现代和声的谱面证据")),
    ("score-review.html", ("Composition Review", "作曲分析与复核"),
     ("Inspect observations by measure and revise pitches", "分小节查看观察项和修订音高")),
    ("band-evidence.json", ("Band Arrangement Evidence", "乐队编配素材"),
     ("Harmony, beat, and stem candidates", "和声、节拍与分轨候选")),
    ("midi", ("Basic Pitch MIDI", "Basic Pitch 转写 MIDI"),
     ("Unquantized candidate notes", "未量化候选音符")),
    ("lab", ("MIREX .lab", "MIREX .lab"),
     ("Time-aligned chord labels", "和弦时间标签")),
    ("lead.mid", ("Lead Sheet MIDI", "功能谱 MIDI"),
     ("Quantized melody from the lead sheet", "功能谱里的量化旋律")),
    ("transcribed.mid", ("Transcription Score MIDI", "转写谱 MIDI"),
     ("Quantized notes from the transcription score", "转写谱里的量化音符")),
    ("score.json", ("Score Checks", "谱面自检"),
     ("Measure, quantization, and omission counts", "小节/量化/丢弃统计")),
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


def collect(outdir: Path, *, lang=None, track_dirs=None, review_dirs=()):
    tr = translator(lang)
    tracks = []
    outdir = outdir.resolve()
    batches = track_dirs or (outdir,)
    sources = dict.fromkeys(p for batch in batches for p in sorted(batch.resolve().glob("*.chords.json")))
    for chords_path in sources:
        folder = chords_path.parent
        def relative(path):
            return Path(os.path.relpath(path.resolve(), outdir)).as_posix()

        name = chords_path.name.replace(".chords.json", "")
        doc = load(chords_path)
        song = doc.get("song") or {}
        st = doc.get("structure") or {}
        score = load(folder / f"{name}.score.json")
        score_checks = score.get("checks") or {}
        combined = contains_marker(folder / f"{name}.analysis.md", "<!-- chords-analysis:combined-report -->")
        player = folder / f"{name}.player.html"
        has_review = contains_marker(player, '<details class="review">')
        has_score_evidence = contains_marker(player, 'id="score-evidence"')
        can_edit = contains_marker(player, 'id="chord-edit-data"')
        piano = folder / f"{name}.piano.mid"
        has_voices = bool(doc.get("voices"))
        transcription = doc.get("transcription") or {}
        stem_candidates = (transcription.get("stems") or {}).keys() - {"mix"}
        files = []
        for suffix, labels, descriptions in ARTIFACTS:
            label, desc = tr(*labels), tr(*descriptions)
            p = folder / f"{name}.{suffix}"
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
            entry = {"suffix": suffix, "label": label, "desc": desc, "name": relative(p)}
            if p.suffix == ".musicxml":
                pdf = p.with_suffix(".pdf")
                sheet = p.with_suffix(".sheet.html")
                stamp = p.stat().st_mtime_ns
                if sheet.is_file() and sheet.stat().st_mtime_ns >= stamp:
                    entry.update(name=relative(sheet), secondary=relative(p), secondary_label="MusicXML")
                    if pdf.is_file() and pdf.stat().st_mtime_ns >= stamp:
                        entry["pdf"] = relative(pdf)
                elif pdf.is_file() and pdf.stat().st_mtime_ns >= stamp:
                    entry.update(name=relative(pdf), secondary=relative(p), secondary_label="MusicXML")
            elif suffix == "piano.mid":
                preview = folder / f"{name}.piano-preview.mp3"
                if preview.is_file():
                    entry.update(secondary=relative(preview), secondary_label=tr("Play Piano MIDI", "听钢琴回放"))
            files.append(entry)
        review_prefix = f"{name}.harmony-review"
        reviews = [p for p in folder.iterdir() if p.is_dir() and
                   (p.name == review_prefix or p.name.startswith(review_prefix + "-"))]
        reviews = [*review_dirs, *sorted(reviews, key=lambda p: p.stat().st_mtime_ns, reverse=True)]
        if reviews:
            digest = source_id(chords_path)
            for review in reviews:
                index = review / "index.html"
                manifest = load(review / "review-manifest.json")
                matched = next((t for t in manifest.get("tracks", [])
                                if t.get("baseline_sha256") == digest), None)
                if index.is_file() and matched:
                    files.append({"suffix": "harmony-review", "name": relative(index),
                                  "fragment": matched.get("slug"),
                                  "label": tr("Whole-Recording Harmony Review", "整曲和声复核"),
                                  "desc": tr("Compare the baseline and audition draft", "对照原识别和试听稿")})
                    break
        tracks.append({
            "name": name,
            "title": song.get("title") or name,
            "duration": song.get("duration_sec"),
            "bpm": song.get("tempo_bpm") or st.get("bpm"),
            "meter": song.get("meter") or st.get("meter"),
            "meter_map": st.get("meter_map") or [],
            "key": song.get("key"),
            "ambiguous": song.get("key_ambiguous"),
            "can_edit": can_edit,
            "has_score_evidence": has_score_evidence,
            "files": files,
        })
    return tracks




def report_html(text):
    """Render the headings, lists and tables emitted by the analysis scripts."""
    def inline(value):
        escaped = esc(value)
        escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
        return re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)

    blocks = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line or line.startswith("<!--"):
            continue
        heading = re.match(r"^(#{1,5}) +(.+)$", line)
        if heading:
            level = len(heading[1]) + 1
            blocks.append(f"<h{level}>{inline(heading[2])}</h{level}>")
        elif line.startswith("> "):
            rows = [line[2:].strip()]
            while i < len(lines) and lines[i].strip().startswith("> "):
                rows.append(lines[i].strip()[2:].strip())
                i += 1
            blocks.append("<blockquote>" + " ".join(inline(row) for row in rows) + "</blockquote>")
        elif line.startswith("- "):
            rows = [line[2:]]
            while i < len(lines) and lines[i].startswith("- "):
                rows.append(lines[i][2:])
                i += 1
            blocks.append("<ul>" + "".join(f"<li>{inline(row)}</li>" for row in rows) + "</ul>")
        elif line.startswith("|") and i < len(lines) and re.fullmatch(r"[|: -]+", lines[i]):
            def cells(row, tag):
                return "<tr>" + "".join(f"<{tag}>{inline(value.strip())}</{tag}>"
                                       for value in row.strip().strip("|").split("|")) + "</tr>"
            header = cells(line, "th")
            i += 1
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append(cells(lines[i], "td"))
                i += 1
            blocks.append(f"<table><thead>{header}</thead><tbody>{''.join(rows)}</tbody></table>")
        else:
            blocks.append(f"<p>{inline(line)}</p>")
    return "".join(blocks)


def render(tracks, title, outdir, *, lang=None):
    lang = language_for(lang)
    tr = translator(lang)
    title = title if title is not None else tr("Music Analysis", "音乐分析")

    def anchor(path, label, *, view=False, pane=None, edit=False, fragment=None):
        href = quote(path) + ("?edit=1" if edit else "") + ("#" + quote(fragment) if fragment else "")
        action = ' data-view' if view else ''
        if pane is not None:
            action += f' data-pane="{pane}"'
        return f'<a href="{esc(href)}"{action}>{esc(label)}</a>'

    def primary_score(entry):
        return entry and entry["name"].endswith(".sheet.html")

    score_order = ("transcribed.musicxml", "piano.musicxml", "score.musicxml", "lead.musicxml")
    report_order = ("analysis.md", "map.md", "localkeys.md", "materials.md")
    review_order = ("harmony-review", "review.html", "score-review.html", "separation-review.html",
                    "balance-separation-review.html", "articulation-review.html")
    headers = []
    reports = []
    for i, track in enumerate(tracks):
        files = {entry["suffix"]: entry for entry in track["files"]}
        timeline = files.get("player.html")
        scores = [files[k] for k in score_order if primary_score(files.get(k))]
        review = [files[k] for k in review_order if k in files]
        reports_for_track = ([files["analysis.md"]] if "analysis.md" in files else
                             [files[k] for k in report_order if k in files])
        tabs = []
        used = set()
        if timeline:
            tabs.append(anchor(timeline["name"], tr("Timeline", "时间轴"), view=True))
            used.add(timeline["suffix"])
        if scores:
            tabs.append(anchor(scores[0]["name"], tr("Score", "乐谱"), view=True))
        if reports_for_track:
            tabs.append(anchor(reports_for_track[0]["name"], tr("Analysis", "分析"), view=True, pane=f"report-{i}"))
            text = "\n\n".join((outdir / entry["name"]).read_text(encoding="utf-8-sig")
                               for entry in reports_for_track)
            reports.append(f'<article class="report" id="report-{i}" hidden>{report_html(text)}</article>')
        if timeline and track.get("has_score_evidence"):
            tabs.append(anchor(timeline["name"], tr("Review", "复核"), view=True, fragment="score-evidence"))
        elif review:
            tabs.append(anchor(review[0]["name"], tr("Review", "复核"), view=True,
                               fragment=review[0].get("fragment")))
            used.add(review[0]["suffix"])
        if timeline and track.get("can_edit"):
            tabs.append(anchor(timeline["name"], tr("Edit Chords", "编辑和弦"), view=True, edit=True))
        if not tabs and files:
            first = next(iter(files.values()))
            tabs.append(anchor(first["name"], first["label"]))

        more = []
        alternate_views = [*scores[1:], *(e for e in review if e["suffix"] not in used)]
        if alternate_views:
            links = "".join(f"<li>{anchor(e['name'], e['label'], view=True, fragment=e.get('fragment'))}</li>"
                            for e in alternate_views)
            more.append(f"<h3>{tr('Additional views', '其他谱式与复核')}</h3><ul>{links}</ul>")
        exports = []
        for entry in track["files"]:
            suffix = entry["suffix"]
            if suffix in used or suffix in review_order:
                continue
            if suffix in score_order:
                variants = {}
                original = entry.get("secondary", entry["name"])
                if original.endswith(".musicxml"):
                    variants["MusicXML"] = original
                pdf = entry.get("pdf", entry["name"])
                if pdf.endswith(".pdf"):
                    variants["PDF"] = pdf
                midi = files.get(suffix.replace(".musicxml", ".mid"))
                if midi:
                    variants["MIDI"] = midi["name"]
                    if midi.get("secondary"):
                        variants[tr("Audio", "试听")] = midi["secondary"]
                exports.append(f"<li><strong>{esc(entry['label'])}</strong> " +
                               "".join(anchor(path, kind) for kind, path in variants.items()) + "</li>")
            elif suffix in {"score.mid", "lead.mid", "transcribed.mid", "piano.mid"} and (
                    suffix.replace(".mid", ".musicxml") in files):
                continue
            else:
                links = anchor(entry["name"], entry["label"])
                if entry.get("secondary"):
                    links += anchor(entry["secondary"], entry["secondary_label"])
                exports.append(f"<li>{links}</li>")
        if exports:
            more.append(f"<h3>{tr('Files and diagnostics', '文件与诊断')}</h3><ul>{''.join(exports)}</ul>")
        if more:
            more_html = (f'<details class="more"><summary>{tr("More outputs", "更多产物")}</summary>'
                         f'<div class="more-content">{"".join(more)}</div></details>')
        else:
            more_html = ""

        meter = track.get("meter_map", [])
        meters = list(dict.fromkeys(f"{m['numerator']}/{m['denominator']}" for m in meter))
        if not meters and track.get("meter"):
            meter_value = track["meter"]
            meters = ["/".join(map(str, meter_value)) if isinstance(meter_value, list) else f"{meter_value}/4"]
        duration = track.get("duration") or 0
        timing = [f"{int(duration)//60}:{int(duration)%60:02d}"] if duration else []
        if track.get("bpm"):
            timing.append(f"{track['bpm']} BPM")
        timing.extend([" → ".join(meters)] if meters else [])
        if track.get("key"):
            key = track["key"]
            if track.get("ambiguous"):
                key += tr(" (uncertain)", "（待核）")
            timing.append(key)
        hidden = " hidden" if i else ""
        headers.append(f'<section class="track" id="track-{i}"{hidden}>'
                       f'<span class="summary">{esc(" · ".join(timing))}</span>'
                       f'<div class="actions"><nav aria-label="{tr("Views", "视图")}">{"".join(tabs)}</nav>'
                       f'{more_html}</div></section>')

    if len(tracks) == 1:
        selection = f"<h1>{esc(tracks[0]['title'])}</h1>"
    else:
        options = "".join(f'<option value="{i}">{esc(t["title"])}</option>' for i, t in enumerate(tracks))
        selection = f'<label class="track-picker">{tr("Track", "曲目")} <select id="tracks">{options}</select></label>'
    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<style>
:root{{
  color-scheme:light;
  --bg:#f6f4ef;--surface:#ffffff;--surface-2:#f0ede6;--surface-hover:#e7e2d8;
  --ink:#18181b;--ink-2:#52525b;--ink-3:#71717a;
  --line:#e4e0d8;--line-strong:#cfc9bc;
  --accent:#0f5c52;--accent-hover:#0b4840;--accent-soft:#e3f1ee;--accent-border:#96c9bf;
  --shadow-sm:0 1px 2px rgba(24,24,27,.05);
  --shadow-lg:0 14px 36px rgba(24,24,27,.12),0 2px 6px rgba(24,24,27,.06);
  --font-sans:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Hiragino Sans GB","Noto Sans SC","Segoe UI",sans-serif;
  --font-serif:"Iowan Old Style","New York","Songti SC","Noto Serif SC",Georgia,serif;
  --font-mono:"SF Mono",ui-monospace,"JetBrains Mono",Menlo,Consolas,monospace;
  font:15px/1.6 var(--font-sans);color:var(--ink);background:var(--bg);
}}
*{{box-sizing:border-box}}
body{{margin:0;min-height:100dvh;display:flex;flex-direction:column;background:var(--bg);color:var(--ink);-webkit-font-smoothing:antialiased}}
header{{
  position:sticky;top:0;z-index:20;
  background:rgba(255,255,255,.92);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
  border-bottom:1px solid var(--line);box-shadow:var(--shadow-sm);
  padding:12px clamp(16px,3vw,32px);
  display:flex;flex-direction:column;gap:8px;
}}
.header-top{{display:flex;align-items:center;justify-content:space-between;gap:12px;min-height:30px}}
.header-top>h1{{
  font-family:var(--font-serif);font-size:clamp(1.2rem,2.2vw,1.42rem);
  font-weight:700;letter-spacing:-.02em;margin:0;color:var(--ink);line-height:1.25;
}}
.track-picker{{display:inline-flex;align-items:center;gap:8px;font-weight:600;font-size:.9rem;color:var(--ink-2)}}
select{{
  font:600 .92rem/1.3 var(--font-sans);color:var(--ink);
  background:var(--surface);border:1px solid var(--line-strong);border-radius:8px;
  padding:6px 12px;cursor:pointer;box-shadow:var(--shadow-sm);
  transition:border-color .15s,box-shadow .15s;
}}
select:hover{{border-color:var(--accent)}}
select:focus-visible,a:focus-visible,summary:focus-visible{{outline:2px solid var(--accent);outline-offset:2px}}
.track{{flex:1 1 100%;display:flex;flex-direction:column;gap:8px}}
.summary{{
  display:inline-flex;flex-wrap:wrap;align-items:center;gap:6px;
  color:var(--ink-2);font-family:var(--font-mono);font-size:.79rem;
  letter-spacing:-.01em;margin:0;
}}
.actions{{display:flex;align-items:center;gap:10px;flex-wrap:wrap}}
nav{{
  display:inline-flex;flex-wrap:wrap;gap:3px;padding:3px;
  background:var(--surface-2);border:1px solid var(--line);border-radius:10px;
}}
a{{color:var(--accent);text-decoration-thickness:1px;text-underline-offset:3px;transition:color .15s,background .15s}}
a:hover{{color:var(--accent-hover)}}
nav a{{
  padding:6px 13px;text-decoration:none;border-radius:7px;
  font-size:.87rem;font-weight:550;color:var(--ink-2);line-height:1.3;
  transition:background .15s,color .15s,box-shadow .15s;
}}
nav a:hover{{background:rgba(255,255,255,.72);color:var(--ink)}}
nav a[aria-current="page"]{{
  color:#fff;background:var(--accent);font-weight:600;
  box-shadow:0 1px 3px rgba(15,92,82,.28);
}}
[hidden]{{display:none!important}}
.more{{position:relative;z-index:25}}
.more summary{{
  list-style:none;cursor:pointer;display:inline-flex;align-items:center;gap:6px;
  padding:6px 12px;border-radius:8px;font-size:.86rem;font-weight:550;color:var(--ink-2);
  background:var(--surface);border:1px solid var(--line-strong);box-shadow:var(--shadow-sm);
  transition:background .15s,border-color .15s,color .15s;
}}
.more summary::-webkit-details-marker{{display:none}}
.more summary::after{{content:"▾";font-size:.75em;opacity:.7;transition:transform .15s}}
.more[open] summary{{background:var(--accent-soft);border-color:var(--accent-border);color:var(--accent)}}
.more[open] summary::after{{transform:rotate(180deg)}}
.more summary:hover{{background:var(--surface-2);color:var(--ink)}}
.more-content{{
  position:absolute;z-index:40;left:0;top:calc(100% + 8px);
  width:min(30rem,calc(100vw - 32px));max-height:70vh;overflow:auto;
  background:var(--surface);padding:14px 18px 16px;border-radius:14px;
  border:1px solid var(--line);box-shadow:var(--shadow-lg);
}}
.more-content h3{{
  font-size:.74rem;font-weight:700;letter-spacing:.06em;text-transform:uppercase;
  color:var(--ink-3);margin:14px 0 6px;padding-bottom:4px;border-bottom:1px solid var(--line);
}}
.more-content h3:first-child{{margin-top:2px}}
.more-content ul{{list-style:none;padding:0;margin:0}}
.more-content li{{
  padding:6px 0;font-size:.88rem;border-bottom:1px dashed var(--line);
  display:flex;flex-wrap:wrap;align-items:center;gap:4px 10px;
}}
.more-content li:last-child{{border-bottom:0}}
.more-content li strong{{color:var(--ink);font-weight:600;margin-right:auto}}
.more-content li a{{
  text-decoration:none;padding:2px 8px;border-radius:6px;font-size:.82rem;font-weight:550;
  background:var(--surface-2);color:var(--accent);
}}
.more-content li a:hover{{background:var(--accent-soft)}}
.external{{
  font-size:.82rem;font-weight:550;color:var(--ink-2);text-decoration:none;
  padding:5px 10px;border-radius:7px;border:1px solid transparent;margin-left:auto;
}}
.external:hover{{background:var(--surface-2);color:var(--accent);border-color:var(--line)}}
main{{flex:1;min-height:70vh;display:flex;flex-direction:column}}
iframe{{width:100%;flex:1;height:calc(100dvh - 122px);min-height:460px;border:0;background:var(--bg)}}
.report{{
  width:min(920px,calc(100% - 32px));margin:22px auto 48px;
  background:var(--surface);border:1px solid var(--line);border-radius:16px;
  box-shadow:var(--shadow-sm);padding:28px clamp(20px,4vw,42px);overflow:auto;
}}
.report h1,.report h2,.report h3{{font-family:var(--font-serif);color:var(--ink);letter-spacing:-.015em}}
.report h1{{font-size:1.75rem;margin:0 0 12px;padding-bottom:12px;border-bottom:1px solid var(--line)}}
.report h2{{font-size:1.25rem;margin:28px 0 10px;color:var(--accent)}}
.report h3{{font-size:1.03rem;margin:20px 0 8px}}
.report p{{margin:8px 0 12px;color:var(--ink-2)}}
.report ul{{padding-left:1.35rem;margin:6px 0 14px}}
.report li{{margin:4px 0}}
.report code{{
  font-family:var(--font-mono);font-size:.86em;background:var(--surface-2);
  color:var(--ink);padding:2px 6px;border-radius:5px;border:1px solid var(--line);
}}
.report blockquote{{
  margin:14px 0;padding:10px 14px;border-left:3px solid var(--accent);
  background:var(--surface-2);border-radius:0 8px 8px 0;color:var(--ink-2);font-size:.92rem;
}}
.report table{{width:100%;border-collapse:collapse;margin:14px 0;font-size:.88rem;font-variant-numeric:tabular-nums}}
.report th,.report td{{padding:8px 12px;border-bottom:1px solid var(--line);text-align:left}}
.report th{{background:var(--surface-2);color:var(--ink-2);font-weight:650;font-size:.8rem;letter-spacing:.02em}}
.report tbody tr:hover{{background:#faf9f6}}
@media(max-width:620px){{
  header{{padding:10px 12px}}
  .external{{margin-left:0}}
  .report{{width:calc(100% - 16px);margin:12px auto 28px;padding:18px 14px;border-radius:12px}}
}}
</style></head><body>
<header><div class="header-top">{selection}<a class="external" id="external" target="_blank" rel="noopener" hidden>{tr("Open current view in new tab", "在新标签打开当前视图")}</a></div>{"".join(headers)}
</header>
<main><iframe id="viewer" title="{tr('Current analysis view', '当前分析视图')}" allow="autoplay" hidden></iframe>
{"".join(reports)}</main>
<!-- Generated by 10_bundle.py -->
<script>
const frame = document.getElementById('viewer');
const external = document.getElementById('external');
const tracks = document.getElementById('tracks');
let current = null;
function closeMore() {{
  for (const panel of document.querySelectorAll('details.more[open]')) panel.open = false;
}}
function openView(link) {{
  closeMore();
  if (current) current.removeAttribute('aria-current');
  link.setAttribute('aria-current','page');
  current = link;
  const pane = link.dataset.pane;
  for (const report of document.querySelectorAll('.report')) report.hidden = report.id !== pane;
  frame.hidden = Boolean(pane);
  const url = pane ? 'about:blank' : link.href;
  if (frame.getAttribute('src') !== url) frame.src = url;
  external.hidden = Boolean(pane);
  external.href = link.href;
}}
document.addEventListener('click', event => {{
  if (!event.target.closest('details.more')) closeMore();
}});
document.addEventListener('keydown', event => {{
  if (event.key === 'Escape') closeMore();
}});
for (const link of document.querySelectorAll('[data-view]')) {{
  link.addEventListener('click', event => {{
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    openView(link);
    const panel = link.closest('details');
    if (panel) panel.open = false;
  }});
}}
function selectTrack(index) {{
  const selected = document.getElementById('track-' + index);
  if (!selected) return;
  for (const track of document.querySelectorAll('.track')) track.hidden = track !== selected;
  const link = selected.querySelector('nav [data-view]');
  if (link) openView(link);
  else {{
    frame.hidden = external.hidden = true;
    frame.src = 'about:blank';
    for (const report of document.querySelectorAll('.report')) report.hidden = true;
  }}
}}
if (tracks) tracks.addEventListener('change', () => selectTrack(tracks.value));
selectTrack(tracks ? tracks.value : 0);
</script></body></html>"""


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="bundle all artifacts into out/index.html")
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--track-dir", type=Path, action="append",
                    help="Include existing track outputs from this directory (repeatable)")
    ap.add_argument("--review-dir", type=Path, action="append", default=[],
                    help="Include a matching review bundle (repeatable)")
    ap.add_argument("--title")
    add_language_argument(ap)
    args = ap.parse_args()
    outdir = Path(args.outdir)
    tracks = collect(outdir, lang=args.lang, track_dirs=args.track_dir, review_dirs=args.review_dir)
    if not tracks:
        print(f"no *.chords.json under {outdir}", file=sys.stderr)
        sys.exit(1)
    page = render(tracks, args.title, outdir, lang=args.lang)
    out = outdir / "index.html"
    out.write_text(page, encoding="utf-8")
    print(f"[bundle] {len(tracks)} tracks -> {out}")


if __name__ == "__main__":
    main()
