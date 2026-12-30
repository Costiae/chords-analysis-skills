#!/usr/bin/env python3
"""Step 4f: 生成人工核对页(自包含 HTML/SVG,直接用浏览器打开)。

为什么需要
----------
AI 会错,人得能一眼看出来错在哪。这份页面把四层证据并排画在同一时间轴上:

  段落带   : 结构模型的分段 + 材料号 + 段级调性
  和弦轨   : 每个和弦的区间与标签;两引擎冲突的标橙色
  旋律轨   : 音符 piano-roll;被八度折返修正的音标红
  低音轨   : 音符 piano-roll;低音是转位判定的依据

再附一张乐段表(材料/旋律走向/收束级数),方便人工对着音频抽查。

不依赖任何库,输出单文件:
  out/<name>.review.html

用法:
  python 09_review.py out/<name>.chords.json [--outdir out] [--px 8]
"""
import argparse
import html
import json
import sys
from pathlib import Path

import numpy as np

from i18n import add_language_argument, language_for, translator

PX_PER_SEC = 8.0
MARGIN_L = 130
MARGIN_R = 20
PAD = 18

MELODY_LO, MELODY_HI = 45, 88      # A2..E6
BASS_LO, BASS_HI = 24, 60          # C1..C4

SECTION_COLORS = {
    "intro": "#e8eaf6", "inst": "#ede7f6", "verse": "#e3f2fd",
    "chorus": "#fff3e0", "bridge": "#f3e5f5", "solo": "#e8f5e9",
    "outro": "#fce4ec", "start": "#f5f5f5",
}


def esc(s):
    return html.escape(str(s), quote=True)


def pitch_y(midi, lo, hi, top, height):
    hi = max(hi, lo + 1)
    frac = (midi - lo) / (hi - lo)
    return top + height - frac * height


def fold_into(midi, lo, hi):
    while midi > hi:
        midi -= 12
    while midi < lo:
        midi += 12
    return midi


def drum_onsets(path):
    """鼓 stem -> onset 列表 [(time, 'low'|'high'|'mid')]。

    只做**参考显示**,不写成音符:onset 检测能告诉你"这里有没有打",但
    分不出 kick/snare/hihat 的准确音色。低频/高频只是频带能量的相对判断。
    """
    try:
        import librosa
        y, sr = librosa.load(str(path), sr=22050, mono=True)
        if y.size == 0:
            return []
        env = librosa.onset.onset_strength(y=y, sr=sr)
        times = librosa.onset.onset_detect(onset_envelope=env, sr=sr, units="time")
        if len(times) == 0:
            return []
        hop = 256
        S = np.abs(librosa.stft(y, n_fft=1024, hop_length=hop))
        freqs = librosa.fft_frequencies(sr=sr, n_fft=1024)
        lo = freqs < 150
        hi = freqs > 2500
        out = []
        for t in times:
            col = min(max(int(t * sr / hop), 0), S.shape[1] - 1)
            e = S[:, col] ** 2
            low_e = float(e[lo].sum())
            hi_e = float(e[hi].sum())
            kind = "low" if low_e > hi_e * 1.5 else ("high" if hi_e > low_e * 1.5 else "mid")
            out.append((round(float(t), 3), kind))
        return out
    except Exception:
        return []


REVIEW_CSS = """
.note-overview{padding:18px 20px;color:#18181b;background:#ffffff;font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Noto Sans SC","Segoe UI",sans-serif}
.note-overview h1{font-family:"Iowan Old Style","New York","Songti SC",Georgia,serif;font-size:1.3rem;margin:0 0 6px;letter-spacing:-.015em}
.note-overview .meta{color:#52525b;font-family:"SF Mono",ui-monospace,Menlo,Consolas,monospace;font-size:12px;margin-bottom:12px}
.note-overview .legend{display:flex;flex-wrap:wrap;gap:6px 14px;margin-bottom:12px;padding:8px 12px;background:#f6f4ef;border:1px solid #e4e0d8;border-radius:10px}
.note-overview .legend span{display:inline-flex;align-items:center;font-size:12px;color:#3f3f46;font-weight:500}
.note-overview .sw{display:inline-block;width:11px;height:11px;border-radius:3px;margin-right:6px;flex-shrink:0}
.note-overview .timeline{overflow-x:auto;border:1px solid #e4e0d8;border-radius:10px;margin:8px 0 16px;background:#fff;box-shadow:inset 0 1px 2px rgba(24,24,27,.03)}
.note-overview .sections{overflow-x:auto;border:1px solid #e4e0d8;border-radius:10px}
.note-overview table{width:100%;border-collapse:collapse;font-size:12.5px;font-variant-numeric:tabular-nums}
.note-overview th,.note-overview td{border-bottom:1px solid #ece8e0;padding:8px 12px;text-align:left}
.note-overview th{background:#f6f4ef;color:#52525b;font-weight:650;font-size:11.5px;letter-spacing:.02em}
.note-overview tbody tr:last-child td{border-bottom:0}
.note-overview tbody tr:hover{background:#faf9f6}
.note-overview .note{color:#71717a;font-size:12px;line-height:1.6;margin:12px 0 0}
.note-overview code{background:#f0ede6;padding:2px 6px;border-radius:5px;font-family:"SF Mono",ui-monospace,Menlo,Consolas,monospace}
"""


def build_html(chords_doc, voices, materials, struct, px, drums=None, *, embedded=False, lang=None):
    lang = language_for(lang)
    tr = translator(lang)
    song = chords_doc.get("song") or {}
    chords = chords_doc.get("chords") or []
    segs = (chords_doc.get("structure") or {}).get("segments") or []
    st = struct or chords_doc.get("structure") or {}
    downbeats = st.get("downbeats") or []
    if isinstance(downbeats, int):
        downbeats = []
    duration = float(song.get("duration_sec") or max(c["end"] for c in chords))
    width = MARGIN_L + duration * px + MARGIN_R

    melody = ((voices.get("melody") or {}).get("notes") or [])
    bass = ((voices.get("bass") or {}).get("notes") or [])

    mat = {}
    for s in (materials or {}).get("segments") or []:
        mat[round(s["start"], 2)] = s

    # 布局
    y_sec = PAD
    h_sec = 34
    y_drum = y_sec + h_sec + 8
    h_drum = 24
    y_chord = y_drum + h_drum + 8
    h_chord = 44
    y_mel = y_chord + h_chord + 12
    h_mel = 150
    y_bass = y_mel + h_mel + 12
    h_bass = 90
    y_axis = y_bass + h_bass + 8
    height = y_axis + 44

    x0 = MARGIN_L

    def x(t):
        return x0 + t * px

    parts = []
    add = parts.append

    add(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{height:.0f}" '
        f'font-family="Segoe UI, Microsoft YaHei, sans-serif" font-size="11">')
    add(f'<rect x="0" y="0" width="{width:.0f}" height="{height:.0f}" fill="#ffffff"/>')

    # 段落带
    for s in segs:
        a, b = float(s["start"]), float(s["end"])
        label = s.get("label") or s.get("name") or ""
        color = SECTION_COLORS.get(label, "#f5f5f5")
        add(f'<rect x="{x(a):.1f}" y="{y_sec}" width="{(b-a)*px:.1f}" height="{h_sec}" '
            f'fill="{color}" stroke="#cfd8dc"/>')
        m = mat.get(round(a, 2), {}).get("material")
        txt = label + (f" · {m}" if m else "")
        if (b - a) * px > 34:
            add(f'<text x="{x(a)+4:.1f}" y="{y_sec+14}" fill="#37474f" font-weight="600">{esc(txt)}</text>')
        k = s.get("key") or ""
        if (b - a) * px > 60 and k:
            add(f'<text x="{x(a)+4:.1f}" y="{y_sec+28}" fill="#607d8b">{esc(k)}</text>')
        add(f'<title>{esc(label)} {a:.1f}-{b:.1f}s {esc(k)}</title>')

    # 鼓 onset 参考轨
    add(f'<text x="8" y="{y_drum+11}" fill="#546e7a">{tr("Drum onsets", "鼓 onset")}</text>')
    add(f'<text x="8" y="{y_drum+22}" fill="#90a4ae">{tr("Timing reference", "参考 · 非音符")}</text>')
    add(f'<rect x="{x0}" y="{y_drum}" width="{x(duration)-x0:.1f}" height="{h_drum}" '
        f'fill="#fafafa" stroke="#eeeeee"/>')
    frequency = {"low": tr("low", "低频"), "mid": tr("mid", "中频"), "high": tr("high", "高频")}
    for t, kind in (drums or []):
        if t > duration:
            continue
        color = {"low": "#6d4c41", "high": "#ef6c00", "mid": "#a1887f"}[kind]
        add(f'<line x1="{x(t):.1f}" y1="{y_drum+3}" x2="{x(t):.1f}" y2="{y_drum+h_drum-3}" '
            f'stroke="{color}" stroke-width="2"/>')
        add(f'<title>{tr("Drum onset", "鼓点")} {t:.2f}s ({frequency[kind]})</title>')

    # 和弦轨
    add(f'<text x="8" y="{y_chord+16}" fill="#546e7a">{tr("Chords", "和弦")}</text>')
    for c in chords:
        a, b = float(c["start"]), float(c["end"])
        if b - a <= 0:
            continue
        conflict = c.get("confidence") == "conflict"
        fill = "#ffe0b2" if conflict else "#e1f5fe"
        stroke = "#f57c00" if conflict else "#b3e5fc"
        if c["label"] == "N":
            fill, stroke = "#eeeeee", "#e0e0e0"
        add(f'<rect x="{x(a):.1f}" y="{y_chord}" width="{(b-a)*px:.1f}" height="{h_chord}" '
            f'fill="{fill}" stroke="{stroke}"/>')
        w = (b - a) * px
        if w > 30 and c["label"] != "N":
            add(f'<text x="{x(a)+2:.1f}" y="{y_chord+16}" fill="#01579b">{esc(c["label"])}</text>')
        tip = f'{c["label"]} {a:.1f}-{b:.1f}s {tr("bar", "小节")} {c.get("bar") or "-"}'
        if conflict:
            tip += tr(" (conflict)", "（冲突）")
        add(f'<title>{esc(tip)}</title>')

    # 旋律轨
    add(f'<text x="8" y="{y_mel+16}" fill="#546e7a">{tr("Melody", "旋律")}</text>')
    add(f'<text x="8" y="{y_mel+32}" fill="#90a4ae">{tr("Red: octave corrected", "自动 · 红色=八度修正")}</text>')
    for n in melody:
        m = int(n["midi"])
        fixed = not (MELODY_LO <= m <= MELODY_HI)
        mf = fold_into(m, MELODY_LO, MELODY_HI)
        yy = pitch_y(mf, MELODY_LO, MELODY_HI, y_mel, h_mel)
        add(f'<rect x="{x(float(n["start"])):.1f}" y="{yy:.1f}" '
            f'width="{max(1.5, (float(n["end"])-float(n["start"]))*px):.1f}" height="4" '
            f'rx="1" fill="{"#c62828" if fixed else "#1565c0"}"/>')
        correction = tr(" (octave-corrected)", "（八度修正）") if fixed else ""
        add(f'<title>{esc(n.get("name", m))} {float(n["start"]):.2f}s{correction}</title>')

    # 低音轨
    add(f'<text x="8" y="{y_bass+16}" fill="#546e7a">{tr("Bass", "低音")}</text>')
    add(f'<text x="8" y="{y_bass+32}" fill="#90a4ae">{tr("Inversion evidence", "自动 · 转位依据")}</text>')
    for n in bass:
        m = int(n["midi"])
        mf = fold_into(m, BASS_LO, BASS_HI)
        yy = pitch_y(mf, BASS_LO, BASS_HI, y_bass, h_bass)
        add(f'<rect x="{x(float(n["start"])):.1f}" y="{yy:.1f}" '
            f'width="{max(1.5, (float(n["end"])-float(n["start"]))*px):.1f}" height="4" '
            f'rx="1" fill="#2e7d32"/>')
        add(f'<title>{esc(n.get("name", m))} {float(n["start"]):.2f}s</title>')

    # 网格与时间轴
    for t in downbeats:
        add(f'<line x1="{x(t):.1f}" y1="{y_sec}" x2="{x(t):.1f}" y2="{y_axis}" '
            f'stroke="#eceff1" stroke-width="1"/>')
    t = 0
    while t <= duration:
        add(f'<line x1="{x(t):.1f}" y1="{y_axis}" x2="{x(t):.1f}" y2="{y_axis+5}" stroke="#90a4ae"/>')
        mm, ss = divmod(int(round(t)), 60)
        add(f'<text x="{x(t):.1f}" y="{y_axis+18}" fill="#607d8b" text-anchor="middle">'
            f'{mm}:{ss:02d}</text>')
        t += 30
    add(f'<line x1="{x0}" y1="{y_axis}" x2="{x(duration):.1f}" y2="{y_axis}" stroke="#b0bec5"/>')

    add("</svg>")
    svg = "\n".join(parts)

    # 乐段表
    rows = []
    for s in segs:
        a = round(float(s["start"]), 2)
        m = mat.get(a, {})
        mel = m.get("melody") or {}
        slope = mel.get("slope_per_10s")
        direction = "-"
        if slope is not None:
            tag = "↑" if slope > 1.5 else ("↓" if slope < -1.5 else "→")
            direction = f"{tag} {slope:+.1f}"
        rows.append(
            f"<tr><td>{esc(s.get('label') or s.get('name'))}</td>"
            f"<td>{float(s['start']):.1f}–{float(s['end']):.1f}s</td>"
            f"<td><b>{esc(m.get('material', '-'))}</b></td>"
            f"<td>{esc(s.get('key') or '-')}</td>"
            f"<td>{esc(direction)}</td>"
            f"<td>{esc(m.get('end_chord', '-'))} ({esc(m.get('end_degree', '-'))})</td></tr>")

    chord_count = sum(c["label"] != "N" for c in chords)
    summary = tr(
        "Chords {chords} (conflicts in orange) · Melody notes {melody} · Bass notes {bass} · "
        "Drum onsets {drums} (timing reference) · {scale:.0f}px/s",
        "和弦 {chords} 个（冲突标橙）· 旋律 {melody} 音 · 低音 {bass} 音 · "
        "鼓点 {drums} 个（仅供时间参考）· 横轴 {scale:.0f}px/秒",
        chords=chord_count, melody=len(melody), bass=len(bass), drums=len(drums or []), scale=px)
    heading = "" if embedded else f"<h1>{esc(song.get('title', ''))} · {tr('Review Overview', '人工核对页')}</h1>"
    content = f"""<div class="note-overview">
{heading}
<div class="meta">{esc(summary)}</div>
<div class="legend">
 <span><i class="sw" style="background:#e1f5fe;border:1px solid #b3e5fc"></i>{tr('Chords', '和弦')}</span>
 <span><i class="sw" style="background:#ffe0b2;border:1px solid #f57c00"></i>{tr('Detector conflict', '两引擎冲突')}</span>
 <span><i class="sw" style="background:#1565c0"></i>{tr('Melody', '旋律')}</span>
 <span><i class="sw" style="background:#c62828"></i>{tr('Octave correction', '八度修正')}</span>
 <span><i class="sw" style="background:#2e7d32"></i>{tr('Bass', '低音')}</span>
 <span><i class="sw" style="background:#6d4c41"></i>{tr('Low-frequency drum onsets', '鼓 onset 低频')}</span>
 <span><i class="sw" style="background:#ef6c00"></i>{tr('High-frequency drum onsets', '鼓 onset 高频')}</span>
</div>
<div class="timeline" tabindex="0" aria-label="{tr('Timeline of chords, notes, and drum onsets', '和弦、音符与鼓点时间轴')}">{svg}</div>
<div class="sections"><table>
<thead><tr><th>{tr('Section', '段')}</th><th>{tr('Time', '时间')}</th><th>{tr('Material', '材料')}</th>
<th>{tr('Section key', '段级调')}</th><th>{tr('Melody direction', '旋律走向')}</th><th>{tr('Ending', '收束')}</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>
<p class="note">{tr(
    "Review orange chord conflicts first. Red melody marks indicate octave corrections. "
    "Bass notes provide evidence for slash-chord inversions.",
    "优先核对橙色和弦冲突。旋律红条表示八度修正。低音提供斜杠和弦的转位依据。")}</p>
</div>"""
    if embedded:
        return content
    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(song.get('title',''))} · {tr('Review', '人工核对')}</title>
<style>body{{font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Noto Sans SC","Segoe UI",sans-serif;margin:0;background:#f6f4ef}}.note-overview{{max-width:1280px;margin:20px auto;border:1px solid #e4e0d8;border-radius:14px;box-shadow:0 2px 10px rgba(24,24,27,.05)}}{REVIEW_CSS}</style>
</head><body>{content}</body></html>"""


def load_review_drums(voices, voices_dir, outdir, name, explicit=None):
    drums_path = Path(explicit) if explicit else None
    if drums_path is None and voices.get("separation"):
        from separation import read_separation

        separation = read_separation(voices_dir / voices["separation"])
        if separation:
            drums_path = separation[1]["drums"]
    if drums_path is None:
        candidates = (outdir / ".stems" / f"{name}.44k" / "drums.wav",
                      outdir / ".stems" / name / "drums.wav")
        drums_path = next((p for p in candidates if p.is_file()), None)
    return drum_onsets(drums_path) if drums_path else []


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="human review page")
    ap.add_argument("chords", help="out/<name>.chords.json")
    ap.add_argument("--voices", default=None)
    ap.add_argument("--no-voices", action="store_true", help="忽略自动发现的分轨候选")
    ap.add_argument("--materials", default=None)
    ap.add_argument("--struct", default=None)
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--px", type=float, default=PX_PER_SEC, help="pixels per second")
    ap.add_argument("--drums", default=None, help="demucs drums stem (auto-detected if omitted)")
    add_language_argument(ap)
    args = ap.parse_args()

    src = Path(args.chords)
    if not src.exists():
        print(f"not found: {src}", file=sys.stderr)
        sys.exit(1)
    def side(suffix, given):
        if given:
            return Path(given)
        return src.with_name(src.name.replace(".chords.json", suffix))
    vp = side(".voices.json", args.voices)
    mp = side(".materials.json", args.materials)
    sp = side(".struct.json", args.struct)

    doc = json.loads(src.read_text(encoding="utf-8"))
    use_voices = args.voices or not args.no_voices
    voices = json.loads(vp.read_text(encoding="utf-8")) if use_voices and vp.exists() else {}
    mats = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
    struct = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    name = src.name.replace(".chords.json", "")

    drums = load_review_drums(voices, vp.parent, outdir, name, args.drums) if use_voices or args.drums else []

    page = build_html(doc, voices, mats, struct, args.px, drums=drums, lang=args.lang)
    out = outdir / f"{name}.review.html"
    out.write_text(page, encoding="utf-8")
    print(f"[{name}] -> {out}")


if __name__ == "__main__":
    main()
