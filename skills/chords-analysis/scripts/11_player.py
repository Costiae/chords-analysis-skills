#!/usr/bin/env python3
"""Step 4h: 播放器式谱面 —— 播放原曲,谱面跟着走。

和 09_review 的区别
-------------------
review 页是"横向总览 + 人工核对";这一页是**跟随播放的谱面**:
音频在放,红色播放头在谱上移动,当前音高亮,当前和弦高亮,视口自动滚动。

实现选择
--------
没有用 MusicXML 渲染库(需要联网/CDN,且排版引擎对量化错误很敏感),
而是**直接用 chords.json / voices.json 里的音符画简化五线谱**:
  - 五线谱线、小节线、拍点、变音记号、符干、加线
  - **按段落调号**:每个音用"它所在乐段"的调号拼写;段内换调(由 06_local_keys
    的可靠缺口给出)也会切开,调号符号画在每次换调处;只有调外音才单独标升降号
  - **段落带第二行是调式**,段内换调显示为 "Bb major → A major",左侧色条按调区分
  - **只画散点**:音高 + 出现时刻;不画符干/符尾/时值线——转写出的音符长度
    不足以判定时值,画出来等于假装知道节奏。横向间距本身就是节奏。
  - **白色描边**,把点从谱线里分离出来
  - 上方和弦符号 + 段落带(标签·材料·调)
  - 音符位置来自 seconds,所以和音频严格同步(不依赖量化)
这是"可读的谱面",不是排版成品。

音频:用 ffmpeg 生成 96k 单声道 AAC 预览(out/audio/<name>.m4a);
没有 ffmpeg 就退化为引用原文件。

用法:
  python 11_player.py out/<name>.chords.json --outdir out [--px 70]
"""
import argparse
import base64
import html
import json
import os
import shutil
import subprocess
import sys
from importlib import import_module
from pathlib import Path

from i18n import add_language_argument, language_for, translator

PX_PER_SEC = 70.0
LEFT = 96
TOP = 0
SEC_H = 38
CHORD_Y = 66
TREBLE_TOP, TREBLE_BOT = 102, 138          # 五线,线距 9
BASS_TOP, BASS_BOT = 196, 232
SPACE = 9.0                                # 线距
HALF = SPACE / 2.0
HEIGHT = 314
PLAYHEAD_COLOR = "#d93829"

SHARP = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
FLAT = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
LETTER_STEP = {"C": 0, "D": 1, "E": 2, "F": 3, "G": 4, "A": 5, "B": 6}
NATURAL_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
FLAT_MAJOR_PCS = {5, 10, 3, 8, 1, 6, 11}
FLAT_MINOR_PCS = {2, 7, 0, 5, 10, 3, 8}


def esc(s):
    return html.escape(str(s), quote=True)


def score_review(chords_path, doc, voices, playable, tr):
    from score_evidence import (chord_components, model_candidates, step_motion, symbolic_candidates,
                                transcription_for, voice_check)

    digest = doc.get("song", {}).get("source_sha256")
    trans = transcription_for(chords_path, digest)
    if not trans:
        return ""

    def position(t):
        label = f"{int(t // 60)}:{t % 60:06.3f}"
        return (f'<button type="button" data-evidence-time="{t:.3f}">{label}</button>'
                if playable else label)

    def pitch(midi):
        return f"{SHARP[midi % 12]}{midi // 12 - 1}"

    def row(t, b, label, evidence):
        cells = "".join(f"<td>{esc(v)}</td>" for v in (f"{b:.3f} s", label, evidence))
        return f"<tr><td>{position(t)}</td>{cells}</tr>"

    def group(title, rows, *, is_open=False):
        if not rows:
            return ""
        heads = [tr("Jump to", "跳到原曲"), tr("End", "结束"), tr("Source", "对照项"), tr("Evidence", "证据")]
        columns = "".join(f"<th scope=\"col\">{txt}</th>" for txt in heads)
        return (f'<details{" open" if is_open else ""}><summary>{title} · {len(rows)}</summary>'
                f'<div class="evidence-table"><table><thead><tr>{columns}</tr></thead>'
                f'<tbody>{"".join(rows)}</tbody></table></div></details>')

    voice_rows = []
    for item in voice_check(chords_path, trans)["rows"]:
        written = ", ".join(pitch(m) for m in item["written_midi"]) or tr("no matching event", "该窗无对应事件")
        heard = pitch(item["midi"])
        voice_rows.append(row(item["start"], item["end"], tr("Vocal", "人声"),
                              tr(f"Measured {heard} · transcription {written}", f"测得 {heard} · 转写 {written}")))

    # Compare within the same interval. Candidate ranks never change the audio timeline.
    harmony_rows = []
    chords = doc["chords"]
    notes = sorted(trans["notes"], key=lambda n: n["start"])
    active, cursor = [], 0
    for chord in chords:
        start, end, label = chord["start"], chord["end"], chord["label"]
        active = [n for n in active if n["end"] > start]
        while cursor < len(notes) and notes[cursor]["start"] < end:
            if notes[cursor]["end"] > start:
                active.append(notes[cursor])
            cursor += 1
        peers = symbolic_candidates(active, start, end)
        if peers and chord_components(peers[0]["label"]) != chord_components(label):
            harmony_rows.append(row(start, end, label, " / ".join(p["label"] for p in peers)))

    bachi_rows = [row(c["start"], c["end"], "BACHI", c["label"] or c["raw_label"])
                  for c in model_candidates(chords_path, digest, 0., float("inf"), trans)]
    melody = voices.get("melody", {}).get("notes", []) if voices.get("source_sha256") == digest else []
    motion_rows = [row(c["start"], c["resolution"], c["label"],
                       " → ".join(map(pitch, c["midi"])) + " · " + tr("4→3 motion", "四度走向三度"))
                   for c in step_motion(melody, chords, 0., float("inf")) if c["kind"] == "four_to_three"]
    contents = [
        group(tr("Vocal gaps and pitch conflicts", "人声漏音与音高冲突"), voice_rows, is_open=True),
        group(tr("Chords suggested by the transcribed notes", "转写音符给出的和弦备选"), harmony_rows),
        group(tr("BACHI predictions", "BACHI 和弦候选"), bachi_rows),
        group(tr("Possible 4→3 voice motion", "同声部四度走向三度的候选"), motion_rows),
    ]
    if not any(contents):
        return ""
    title = tr("Recording and score cross-check", "原曲与谱面交叉核对")
    hint = tr("Voice measurements, note-derived chord candidates, and voice motion for review.",
              "测量与转写出现分歧时可跳到原曲。和弦备选来自当前转写，四度走向三度仍需检查其准备与低音。")
    return ('<details class="review evidence" id="score-evidence">'
            f'<summary>{title}</summary><p>{hint}</p>{"".join(contents)}</details>')


def parse_key(ks):
    try:
        root, mode = ks.split(" ", 1)
    except ValueError:
        return 0, "major"
    root = root.replace("♭", "b").replace("♯", "#")
    base = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}[root[0]]
    for ch in root[1:]:
        if ch == "#":
            base += 1
        elif ch == "b":
            base -= 1
    return base % 12, ("minor" if mode.startswith("min") else "major")


def key_scale(root, mode):
    steps = (0, 2, 3, 5, 7, 8, 10) if mode == "minor" else (0, 2, 4, 5, 7, 9, 11)
    pcs = {(root + s) % 12 for s in steps}
    if mode == "minor":
        pcs.add((root + 11) % 12)
    return pcs


def natural_scale(root, mode):
    """自然音阶(小调不含和声导音)——调号用这个。"""
    steps = (0, 2, 3, 5, 7, 8, 10) if mode == "minor" else (0, 2, 4, 5, 7, 9, 11)
    return {(root + s) % 12 for s in steps}


def key_signature(ks):
    """调号 -> {letter: accidental}。

    不能用"音级是否在音阶里"推,因为半音相邻时会有歧义(比如 D♭ 大调里
    D 同时挨着 D♭ 和 E♭)。调号本质是五度圈:先求调在五度圈上的位置,
    再按 ♯F C G D A E B / ♭B E A D G C F 的顺序落升降号。
    """
    root, mode = parse_key(ks)
    if mode == "minor":
        root = (root + 3) % 12          # 关系大调
    fifths = {0: 0, 7: 1, 2: 2, 9: 3, 4: 4, 11: 5, 6: 6,
              1: -5, 8: -4, 3: -3, 10: -2, 5: -1}
    n = fifths[root]
    sig = {letter: 0 for letter in NATURAL_PC}
    if n > 0:
        for letter in ("F", "C", "G", "D", "A", "E", "B")[:n]:
            sig[letter] = 1
    elif n < 0:
        for letter in ("B", "E", "A", "D", "G", "C", "F")[:-n]:
            sig[letter] = -1
    return sig


def is_flat_key(ks):
    root, mode = parse_key(ks)
    return root in (FLAT_MINOR_PCS if mode == "minor" else FLAT_MAJOR_PCS)


def spell(midi, flats, sig):
    """midi -> (letter, accidental, step, y_offset_from_letter)。"""
    name = (FLAT if flats else SHARP)[midi % 12]
    letter = name[0]
    acc = name.count("#") - name.count("b")
    octave = midi // 12 - 1
    step = octave * 7 + LETTER_STEP[letter]
    # 调号里该字母的默认升降
    show = None
    if acc != 0 and sig.get(letter, 0) != acc:
        show = "♯" if acc > 0 else "♭"
    elif acc == 0 and sig.get(letter, 0) != 0:
        show = "♮"
    return letter, acc, step, show


def staff_y(step, staff):
    if staff == "treble":
        return TREBLE_BOT - (step - (4 * 7 + 2)) * HALF   # 底线 E4
    return BASS_BOT - (step - (2 * 7 + 4)) * HALF         # 底线 G2


def staff_bounds(staff):
    if staff == "treble":
        return 4 * 7 + 2, 4 * 7 + 2 + 8   # E4..F5
    return 2 * 7 + 4, 2 * 7 + 4 + 8       # G2..A3


def ledger_steps(step, staff):
    lo, hi = staff_bounds(staff)
    out = []
    if step < lo:
        s = lo - 2
        while s >= step:
            out.append(s)
            s -= 2
    elif step > hi:
        s = hi + 2
        while s <= step:
            out.append(s)
            s += 2
    return out


def find_audio(outdir: Path, name: str):
    for cand in (outdir.parent / "audio" / f"{name}.flac",
                 outdir.parent / "audio" / f"{name}.wav",
                 outdir.parent / "audio" / f"{name}.mp3",
                 outdir.parent / "audio" / f"{name}.m4a",
                 outdir / ".resampled" / f"{name}.44k.wav"):
        if cand.exists():
            return cand
    return None


def ensure_preview(src: Path, outdir: Path, name: str):
    """生成 96k 单声道 AAC 预览,返回相对 out/ 的路径。"""
    adir = outdir / "audio"
    adir.mkdir(parents=True, exist_ok=True)
    dst = adir / f"{name}.m4a"
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return f"audio/{dst.name}"
    ff = shutil.which("ffmpeg")
    if not ff:
        return None
    try:
        subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(src),
                        "-vn", "-ac", "1", "-c:a", "aac", "-b:a", "96k", str(dst)],
                       check=True)
        return f"audio/{dst.name}"
    except Exception:
        return None


def build_page(doc, voices, materials, struct, audio_rel, px, localkeys=None,
               review_html=None, review_css="", *, lang=None, baseline_sha256=None, edit_at=None,
               evidence_html=""):
    lang = language_for(lang)
    tr = translator(lang)
    song = doc.get("song") or {}
    chords = [c for c in (doc.get("chords") or []) if c["label"] != "N"]
    segs = (doc.get("structure") or {}).get("segments") or []
    st = struct or {}
    downbeats = st.get("downbeats") or []
    beats = st.get("beats") or []
    if isinstance(downbeats, int):
        downbeats = []
    if isinstance(beats, int):
        beats = []
    duration = float(song.get("duration_sec") or max((c["end"] for c in doc.get("chords", [])), default=0))
    width = LEFT + duration * px + 80

    melody = ((voices.get("melody") or {}).get("notes") or [])
    bass = ((voices.get("bass") or {}).get("notes") or [])
    mat = {round(s["start"], 2): s for s in (materials or {}).get("segments") or []}

    # 段落调性 -> 每个音符用"它所在段落"的调号,而不是全曲调号。
    # 段内换调(06_local_keys 检出的可靠缺口)也插进来,否则整段都会按段级 key 拼写。
    key_regions = []
    for s in segs:
        if s.get("key"):
            key_regions.append((float(s["start"]), s.get("key"), "section"))

    def section_at(t):
        for s in segs:
            if float(s["start"]) <= t < float(s["end"]):
                return s
        return None

    intra = {}          # 段起点 -> [(pivot, alt_key)]
    # 同一段里可能有多个重叠的缺口(窗口互相覆盖),只保留覆盖率最高的那条,
    # 否则播放器会同时画出 C# minor→G minor 和 Ab minor→C major 两条互相矛盾的换调。
    candidates = []
    for br in (localkeys or {}).get("breaks") or []:
        if br.get("relation") != "departure" or not br.get("alt_reliable"):
            continue
        candidates.append(br)
    candidates.sort(key=lambda b: -float(b.get("alt_coverage") or 0))
    accepted = []
    for br in candidates:
        s, e = float(br["start"]), float(br["end"])
        if any(not (e <= float(a["start"]) or s >= float(a["end"])) for a in accepted):
            continue
        accepted.append(br)
    for br in accepted:
        pivot = float(br.get("worst_start") or br["start"])
        alt = br.get("alt_key")
        sec = section_at(pivot)
        if not sec or not alt:
            continue
        # 离下一段边界太近的"段内换调"没有意义:段级 key 立刻会覆盖它
        nxt = next((s for s in segs if float(s["start"]) > pivot + 1e-6), None)
        if nxt and float(nxt["start"]) - pivot < 6.0:
            continue
        key_regions.append((pivot, alt, "intra"))
        intra.setdefault(round(float(sec["start"]), 2), []).append((pivot, alt))
        # 缺口在段结束前就结束、且剩余足够长时才恢复段级 key
        if (float(br["end"]) < float(sec["end"]) - 6.0 and sec.get("key")):
            key_regions.append((float(br["end"]), sec["key"], "restore"))
    key_regions.sort(key=lambda kv: kv[0])

    key_order = []
    for _, k, _ in key_regions:
        if k and k not in key_order:
            key_order.append(k)
    sig_cache = {}

    def sig_for(ks):
        if ks not in sig_cache:
            sig_cache[ks] = key_signature(ks)
        return sig_cache[ks]

    def key_at(t):
        cur = song.get("key") or "C major"
        for start, ks, _ in key_regions:
            if start <= t + 1e-6:
                cur = ks
            else:
                break
        return cur

    # 调性 -> 色条颜色(按出现顺序分配)
    KEY_COLORS = ["#1565c0", "#6a1b9a", "#00695c", "#ad1457", "#ef6c00", "#37474f"]
    key_color = {k: KEY_COLORS[i % len(KEY_COLORS)] for i, k in enumerate(key_order)}

    def x(t):
        return LEFT + t * px

    parts = []
    add = parts.append
    add(f'<svg id="score" xmlns="http://www.w3.org/2000/svg" width="{width:.0f}" height="{HEIGHT}" '
        f'font-family="Segoe UI, Microsoft YaHei, sans-serif" font-size="11">')
    add(f'<rect x="0" y="0" width="{width:.0f}" height="{HEIGHT}" fill="#ffffff"/>')

    # 段落带(标签 · 材料 / 调式),左侧色条 = 调性
    for s in segs:
        a, b = float(s["start"]), float(s["end"])
        label = s.get("label") or s.get("name") or ""
        m = mat.get(round(a, 2), {}).get("material")
        ks = s.get("key")
        ink = {"intro": "#e8eaf6", "inst": "#ede7f6", "verse": "#e3f2fd",
               "chorus": "#fff3e0", "bridge": "#f3e5f5", "solo": "#e8f5e9",
               "outro": "#fce4ec"}.get(label, "#f5f5f5")
        add(f'<rect x="{x(a):.1f}" y="0" width="{(b-a)*px:.1f}" height="{SEC_H}" fill="{ink}" '
            f'stroke="#cfd8dc"/>')
        if ks:
            add(f'<rect x="{x(a):.1f}" y="0" width="4" height="{SEC_H}" '
                f'fill="{key_color.get(ks, "#90a4ae")}"/>')
        if (b - a) * px > 40:
            add(f'<text x="{x(a)+8:.1f}" y="15" fill="#37474f" font-weight="600">'
                f'{esc(label)}{" · " + esc(m) if m else ""}</text>')
            if ks:
                alt = intra.get(round(a, 2), [])
                key_txt = esc(ks) + (" → " + esc(alt[0][1]) if alt else "")
                add(f'<text x="{x(a)+8:.1f}" y="30" fill="#546e7a">{key_txt}</text>')
        add(f'<title>{esc(label)} {a:.1f}-{b:.1f}s {esc(ks or "")}</title>')

    # 小节线 / 拍点
    for t in downbeats:
        if 0 <= t <= duration:
            add(f'<line x1="{x(t):.1f}" y1="{SEC_H}" x2="{x(t):.1f}" y2="{BASS_BOT+18}" '
                f'stroke="#cfd8dc" stroke-width="1"/>')
    for t in beats:
        if 0 <= t <= duration:
            add(f'<line x1="{x(t):.1f}" y1="{BASS_BOT+6}" x2="{x(t):.1f}" y2="{BASS_BOT+12}" '
                f'stroke="#eceff1"/>')

    # 谱线
    for staff, top in (("treble", TREBLE_TOP), ("bass", BASS_TOP)):
        for i in range(5):
            y = top + i * SPACE
            add(f'<line x1="{LEFT}" y1="{y}" x2="{x(duration):.1f}" y2="{y}" '
                f'stroke="#b0bec5" stroke-width="1"/>')
    add(f'<text x="8" y="{TREBLE_TOP+4}" fill="#607d8b">{tr("Melody", "旋律")}</text>')
    add(f'<text x="8" y="{BASS_TOP+4}" fill="#607d8b">{tr("Bass", "低音")}</text>')

    # 调号:每个调性变化的段落起头画调号符号 + 调名
    SHARP_POS = {"treble": [77, 72, 79, 74, 69, 76, 71],
                 "bass": [53, 48, 55, 50, 45, 52, 47]}
    FLAT_POS = {"treble": [71, 76, 69, 74, 67, 72, 65],
                "bass": [47, 52, 45, 50, 43, 48, 41]}
    key_changes = []
    prev = None
    for start, k, _ in key_regions:
        if k != prev:
            key_changes.append((start, k))
            prev = k
    if not key_changes:
        key_changes = [(0.0, song.get("key") or "C major")]

    for start, ks in key_changes:
        gx = x(start) + 8
        flats = is_flat_key(ks)
        sig = sig_for(ks)
        n_sh = sum(1 for v in sig.values() if v > 0)
        n_fl = sum(1 for v in sig.values() if v < 0)
        add(f'<text x="{gx:.1f}" y="{TREBLE_TOP-18}" fill="#37474f" font-weight="600">'
            f'{esc(ks)}</text>')
        for staff, pos in (("treble", SHARP_POS if n_sh else FLAT_POS),
                           ("bass", SHARP_POS if n_sh else FLAT_POS)):
            count = n_sh if n_sh else n_fl
            for i in range(min(count, 7)):
                midi = pos[staff][i]
                step = spell(midi, flats, sig)[2]
                gy = staff_y(step, staff) + 4
                add(f'<text x="{gx + i * 7:.1f}" y="{gy:.1f}" fill="#455a64" '
                    f'font-size="12">{("♯" if n_sh else "♭")}</text>')

    # 和弦符号
    for c in chords:
        a, b = float(c["start"]), float(c["end"])
        w = (b - a) * px
        if w < 30:
            continue
        cur = " cur" if c.get("confidence") == "conflict" else ""
        add(f'<g class="ch{cur}" data-s="{a:.3f}" data-e="{b:.3f}"><text x="{x(a)+2:.1f}" y="{CHORD_Y}" '
            f'fill="#01579b" font-weight="600">{esc(c["label"])}</text>'
            f'<title>{esc(c["label"])} {a:.1f}s {tr("bar", "小节")} {c.get("bar") or "-"}</title></g>')

    # 音符:只画"音高 + 出现时刻"的散点。
    # 时值(符头/符尾)依赖转写出的音符长度,不可靠,所以不做任何节奏编码;
    # 横向间距本身就是节奏,悬停里给出测得的秒数(不是音符时值)。
    def draw_notes(notes, staff, color):
        for n in notes:
            m = int(n["midi"])
            a, b = float(n["start"]), float(n["end"])
            ks = key_at(a)
            flats = is_flat_key(ks)
            letter, acc, step, show = spell(m, flats, sig_for(ks))
            y = staff_y(step, staff)
            add(f'<g class="nt" data-s="{a:.3f}" data-e="{b:.3f}">')
            for ls in ledger_steps(step, staff):
                ly = staff_y(ls, staff)
                add(f'<line x1="{x(a)-8:.1f}" y1="{ly:.1f}" x2="{x(a)+8:.1f}" y2="{ly:.1f}" '
                    f'stroke="#b0bec5" stroke-width="1"/>')
            # 白色描边光晕:让点从谱线里"浮"出来
            add(f'<ellipse class="halo" cx="{x(a):.1f}" cy="{y:.1f}" rx="6.2" ry="5.0" '
                f'fill="#fff"/>')
            add(f'<ellipse class="head" cx="{x(a):.1f}" cy="{y:.1f}" rx="4.8" ry="3.8" '
                f'fill="{color}" stroke="#ffffff" stroke-width="0.6"/>')
            if show:
                add(f'<text x="{x(a)-12:.1f}" y="{y+4:.1f}" fill="{color}" font-size="11">'
                    f'{show}</text>')
            add(f'<title>{esc(n.get("name") or m)} {a:.2f}s · {tr("measured", "测得")} {b-a:.2f}s · {esc(ks)}</title></g>')

    draw_notes(melody, "treble", "#1e3a8a")
    draw_notes(bass, "bass", "#166534")

    # 播放头
    add(f'<line id="ph" x1="{LEFT}" y1="0" x2="{LEFT}" y2="{HEIGHT}" stroke="{PLAYHEAD_COLOR}" '
        f'stroke-width="2" opacity="0.9"/>')
    add(f'<circle id="phdot" cx="{LEFT}" cy="{SEC_H}" r="3.5" fill="{PLAYHEAD_COLOR}"/>')
    add("</svg>")
    svg = "\n".join(parts)

    audio_tag = (f'<audio id="au" src="{esc(audio_rel)}" preload="auto"></audio>'
                 if audio_rel else '<audio id="au" preload="auto"></audio>')
    missing_audio = tr("Audio is unavailable. You can still scroll and inspect the score.",
                       "音频不可用，仍可滚动查看谱面。")
    audio_note = "" if audio_rel else f'<p class="warn">{esc(missing_audio)}</p>'
    review_label = (tr("Chord, Note, and Drum Candidates", "和弦、音符与鼓点候选") if melody or bass
                    else tr("Chord and Section Overview", "和弦与段落核对图"))
    play, pause = tr("Play", "播放"), tr("Pause", "暂停")
    playback_error = tr("Audio could not be played. Check that the file is readable.",
                        "无法播放，请确认音频文件可读取。")
    review_panel = "" if review_html is None else (
        f'<details class="review"><summary>{review_label}</summary>{review_html}</details>'
    )
    editor_button = editor = editor_lane = editor_code = ""
    if baseline_sha256 and song.get("source_sha256") and doc.get("chords") and duration > 0:
        from timeline_edits import editor_segments
        from harmony import PC_FLAT, PC_SHARP, QUALITY_ALIASES, QUALITY_INTERVALS

        strings = json.dumps({
            "baseline_sha256": baseline_sha256, "source_sha256": song["source_sha256"],
            "segments": editor_segments(doc), "beats": [round(t * 1000) for t in beats],
            "pitch_names": sorted(set(PC_FLAT + PC_SHARP)), "qualities": list(QUALITY_INTERVALS),
            "aliases": QUALITY_ALIASES, "edit_at": edit_at,
        }, ensure_ascii=False).replace("<", "\\u003c")
        editor_button = ('<button id="open-editor" type="button" aria-expanded="false" '
                         'aria-controls="editor-shell">' + tr("Edit chords", "编辑和弦") + "</button>")
        editor_lane = f'<div id="chord-lane" style="width:{width:.1f}px" hidden></div>'
        editor_code = Path(__file__).with_name("chord_timeline.html").read_text(encoding="utf-8")
        editor = f"""
<section class="editor-shell" id="editor-shell" hidden>
 <form class="editor-row" id="edit-fields">
  <label>{tr("Chord", "和弦")} <input id="edit-label" autocomplete="off" size="12"></label>
  <label>{tr("Start (s)", "开始（秒）")} <input id="edit-start" type="number" min="0" step=".001"></label>
  <label>{tr("End (s)", "结束（秒）")} <input id="edit-end" type="number" min="0" step=".001"></label>
  <button>{tr("Apply to clip", "更新片段")}</button>
 </form>
 <div class="editor-row">
  <button id="edit-split" type="button">{tr("Split at playhead", "在播放头切分")}</button>
  <button id="edit-merge" type="button">{tr("Merge with next", "与右侧合并")}</button>
  <label><input id="edit-snap" type="checkbox" checked> {tr("Snap to beats", "吸附拍点")}</label>
  <label><input id="edit-loop" type="checkbox"> {tr("Loop clip", "循环片段")}</label>
  <button id="edit-undo" type="button">{tr("Undo", "撤销")}</button>
  <button id="edit-redo" type="button">{tr("Redo", "重做")}</button>
  <button id="edit-download" type="button">{tr("Export edit file", "导出修订文件")}</button>
  <button id="edit-save" type="button" hidden>{tr("Save to analysis", "写回原分析")}</button>
 </div>
 <p class="editor-status" id="editor-status" role="status"></p>
</section>
<script type="application/json" id="chord-edit-data">{strings}</script>"""

    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(song.get('title',''))} · {tr('Audio-following Player', '跟随播放')}</title>
<style>
 :root{{
   color-scheme:light;
   --bg:#f6f4ef;--surface:#ffffff;--surface-2:#f0ede6;--surface-hover:#e7e2d8;
   --ink:#18181b;--ink-2:#52525b;--ink-3:#71717a;
   --line:#e4e0d8;--line-strong:#cfc9bc;
   --accent:#0f5c52;--accent-hover:#0b4840;--accent-soft:#e3f1ee;--accent-border:#96c9bf;
   --playhead:#d93829;--warn:#b45309;--warn-soft:#fef3c7;
   --font-sans:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Hiragino Sans GB","Noto Sans SC","Segoe UI",sans-serif;
   --font-serif:"Iowan Old Style","New York","Songti SC","Noto Serif SC",Georgia,serif;
   --font-mono:"SF Mono",ui-monospace,"JetBrains Mono",Menlo,Consolas,monospace;
 }}
 *{{box-sizing:border-box}}
 html,body{{margin:0;min-height:100%;background:var(--bg);color:var(--ink);
   font-family:var(--font-sans);-webkit-font-smoothing:antialiased}}
 header{{
   position:sticky;top:0;z-index:10;
   background:rgba(255,255,255,.92);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);
   border-bottom:1px solid var(--line);box-shadow:0 1px 3px rgba(24,24,27,.05);
   padding:12px clamp(14px,2.5vw,26px);
 }}
 h1{{font-family:var(--font-serif);font-size:1.08rem;font-weight:700;letter-spacing:-.015em;margin:0 0 8px;color:var(--ink)}}
 .embedded header h1{{display:none}}
 .embedded header{{padding:9px clamp(14px,2.5vw,26px)}}
 .bar{{display:flex;align-items:center;gap:10px 12px;flex-wrap:wrap;font-size:13px;color:var(--ink-2)}}
 .bar label{{display:inline-flex;align-items:center;gap:6px;cursor:pointer;user-select:none;font-weight:500}}
 button{{
   min-width:3.8rem;min-height:34px;padding:6px 13px;
   border:1px solid var(--line-strong);background:var(--surface);color:var(--ink);
   border-radius:8px;cursor:pointer;font:550 13px/1.2 var(--font-sans);
   box-shadow:0 1px 2px rgba(24,24,27,.04);transition:background .15s,border-color .15s,color .15s,transform .08s;
 }}
 button:hover{{background:var(--surface-2);border-color:#bdb6a7}}
 button:active{{transform:translateY(1px)}}
 #pp{{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:600;min-width:4.4rem;
   box-shadow:0 1px 3px rgba(15,92,82,.26)}}
 #pp:hover{{background:var(--accent-hover);border-color:var(--accent-hover)}}
 #open-editor[aria-expanded="true"]{{background:var(--accent-soft);border-color:var(--accent-border);color:var(--accent)}}
 input[type=range]{{
   flex:1 1 160px;min-width:100px;height:6px;border-radius:999px;
   accent-color:var(--playhead);cursor:pointer;
 }}
 input[type=checkbox]{{accent-color:var(--accent);width:15px;height:15px;cursor:pointer}}
 .time{{
   font-family:var(--font-mono);font-size:12.5px;font-variant-numeric:tabular-nums;
   min-width:102px;text-align:right;color:var(--ink);background:var(--surface-2);
   padding:4px 9px;border-radius:6px;border:1px solid var(--line);
 }}
 .wrap{{
   overflow-x:auto;overflow-y:hidden;background:var(--surface);cursor:pointer;
   border-bottom:1px solid var(--line);box-shadow:inset 0 -1px 0 rgba(24,24,27,.03);
 }}
 .wrap::-webkit-scrollbar{{height:10px}}
 .wrap::-webkit-scrollbar-track{{background:var(--surface-2)}}
 .wrap::-webkit-scrollbar-thumb{{background:#cbc5b9;border-radius:999px;border:2px solid var(--surface-2)}}
 .wrap::-webkit-scrollbar-thumb:hover{{background:#aea798}}
 .hint{{
   font-size:12.5px;color:var(--ink-3);line-height:1.5;
   padding:9px clamp(14px,2.5vw,26px);background:var(--bg);
 }}
 .review{{
   margin:12px clamp(12px,2.5vw,24px) 16px;
   background:var(--surface);border:1px solid var(--line);border-radius:14px;
   box-shadow:0 1px 3px rgba(24,24,27,.05);overflow:hidden;
 }}
 .review summary{{
   cursor:pointer;padding:13px 18px;color:var(--ink);font-size:14px;font-weight:650;
   list-style:none;display:flex;align-items:center;justify-content:space-between;
   background:var(--surface);transition:background .15s;
 }}
 .review summary::-webkit-details-marker{{display:none}}
 .review summary::after{{content:"▾";font-size:12px;color:var(--ink-3);transition:transform .18s}}
 .review[open] summary{{border-bottom:1px solid var(--line);background:#faf9f6;color:var(--accent)}}
 .review[open] summary::after{{transform:rotate(180deg);color:var(--accent)}}
 .review summary:hover{{background:var(--surface-2)}}
 .evidence p{{padding:10px 18px 0;margin:0 0 10px;font-size:13px;color:var(--ink-2)}}
 .evidence-table{{max-height:26rem;overflow:auto;margin:0 18px 16px;border:1px solid var(--line);border-radius:10px}}
 .evidence table{{width:100%;border-collapse:collapse;font-size:13.5px;text-align:left}}
 .evidence th,.evidence td{{padding:8px 12px;border-bottom:1px solid var(--line)}}
 .evidence th{{position:sticky;top:0;background:var(--surface-2);color:var(--ink-2);font-size:12px;font-weight:650;letter-spacing:.02em}}
 .evidence tbody tr:hover{{background:#faf9f6}}
 .evidence button{{white-space:nowrap;min-height:28px;padding:3px 10px;font-size:12px;font-family:var(--font-mono);color:var(--accent);border-color:var(--accent-border);background:var(--accent-soft)}}
 .evidence button:hover{{background:var(--accent);color:#fff;border-color:var(--accent)}}
 :focus-visible{{outline:2px solid var(--accent);outline-offset:2px}}
 #score .nt{{opacity:.68;transition:opacity .08s}}
 #score .nt.on{{opacity:1}}
 #score .nt.on .head{{fill:var(--playhead);stroke:#fff}}
 #score .ch{{opacity:.52;transition:opacity .1s}}
 #score .ch.cur{{opacity:1}}
 #score .ch.cur text{{fill:var(--playhead);font-weight:700}}
 .wrap.editing #score .ch{{visibility:hidden}}
 .warn{{color:var(--warn);background:var(--warn-soft);border-bottom:1px solid #f5d08a;font-size:12.5px;padding:8px clamp(14px,2.5vw,26px);margin:0}}
 {review_css}
</style></head><body>
<header>
 <h1>{esc(song.get('title',''))} · {tr('Audio-following Player', '跟随播放')}</h1>
 <div class="bar">
  <button id="pp" type="button" title="{tr('Play/pause (Space)', '播放/暂停 (空格)')}">{play}</button>
  <input id="seek" type="range" aria-label="{tr('Playback position', '播放位置')}" min="0" max="{duration:.2f}" step="0.01" value="0">
  <span class="time"><span id="cur">0:00</span> / <span id="dur">0:00</span></span>
  <label><input id="follow" type="checkbox" checked> {tr('Follow playback', '跟随')}</label>
  {editor_button}
 </div>
</header>
{audio_tag}
{audio_note}
{editor}
<div class="wrap" id="wrap">{editor_lane}{svg}</div>
<div class="hint">{tr('Click the score to seek. Red marks the current note and chord. Hover to see the recording time.', '点击谱面跳转。红色标出当前音符和和弦。悬停可查看原录音时间。')}</div>
{review_panel}
{evidence_html}
<script>
if(window.self!==window.top) document.documentElement.classList.add('embedded');
const au=document.getElementById('au'), wrap=document.getElementById('wrap');
const ph=document.getElementById('ph'), dot=document.getElementById('phdot');
const seek=document.getElementById('seek'), cur=document.getElementById('cur');
const durEl=document.getElementById('dur'), pp=document.getElementById('pp');
const follow=document.getElementById('follow');
const LEFT={LEFT}, PX={px};
const notes=[...document.querySelectorAll('#score .nt')];
const chs=[...document.querySelectorAll('#score .ch')];
let playing=false, raf=null;

function fmt(t){{ if(!isFinite(t)) return '0:00'; const m=Math.floor(t/60), s=Math.floor(t%60);
  return m+':'+String(s).padStart(2,'0'); }}
function total(){{ return isFinite(au.duration)?au.duration:{duration:.3f}; }}
function setDur(){{ durEl.textContent=fmt(total()); seek.max=total(); }}
au.addEventListener('loadedmetadata',setDur);
au.addEventListener('durationchange',setDur);
setDur();

function activeNotes(t){{
  for(const n of notes){{
    const s=+n.dataset.s, e=+n.dataset.e;
    n.classList.toggle('on', t>=s && t<e+0.02);
  }}
  let curCh=null;
  for(const c of chs){{ if(+c.dataset.s<=t+0.001 && t<+c.dataset.e) curCh=c; }}
  for(const c of chs) c.classList.toggle('cur', c===curCh);
}}
function frame(){{
  const t=au.currentTime;
  const x=LEFT+t*PX;
  ph.setAttribute('x1',x); ph.setAttribute('x2',x);
  dot.setAttribute('cx',x);
  activeNotes(t);
  if(window.chordEditorClock) window.chordEditorClock(t);
  seek.value=t;
  cur.textContent=fmt(t);
  if(follow.checked){{
    const target=x-wrap.clientWidth*0.35;
    if(target>0) wrap.scrollLeft=target; else wrap.scrollLeft=0;
  }}
  if(playing) raf=requestAnimationFrame(frame);
}}
async function toggle(){{
  if(playing){{ au.pause(); playing=false; pp.textContent={json.dumps(play, ensure_ascii=False)}; cancelAnimationFrame(raf); }}
  else {{
    try {{ await au.play(); playing=true; pp.textContent={json.dumps(pause, ensure_ascii=False)}; raf=requestAnimationFrame(frame); }}
    catch (err) {{ pp.title={json.dumps(playback_error, ensure_ascii=False)}; }}
  }}
}}
pp.onclick=toggle;
au.addEventListener('ended',()=>{{playing=false;pp.textContent={json.dumps(play, ensure_ascii=False)};}});
seek.oninput=()=>{{ au.currentTime=+seek.value; if(!playing) frame(); }};
const evidence = document.getElementById('score-evidence');
if (evidence) {{
  const reveal = () => {{
    if (location.hash !== '#score-evidence') return;
    evidence.open = true;
    evidence.scrollIntoView();
  }};
  window.addEventListener('hashchange', reveal);
  reveal();
  evidence.addEventListener('click', ev => {{
    const button = ev.target.closest('button[data-evidence-time]');
    if (!button) return;
    au.currentTime = Number(button.dataset.evidenceTime);
    if (!playing) frame();
  }});
}}
wrap.onclick=(ev)=>{{
  if(ev.target.closest('#chord-lane')) return;
  const r=wrap.querySelector('svg').getBoundingClientRect();
  const x=ev.clientX-r.left;
  const t=Math.max(0,Math.min(total(),(x-LEFT)/PX));
  au.currentTime=t; if(!playing) frame();
}};
document.addEventListener('keydown',(e)=>{{
  if(e.code==='Space' && !e.repeat && !e.target.closest('button,input,summary,a,[tabindex],[contenteditable]')){{
    e.preventDefault(); toggle();
  }}
}});
const requested = Number(new URLSearchParams(location.search).get('t') ?? {json.dumps(edit_at)});
function seekToRequest(){{
  au.currentTime=Math.max(0,Math.min(total(),requested));
  frame();
}}
if(isFinite(requested) && requested>0){{
  if(au.readyState>=1) seekToRequest();
  else au.addEventListener('loadedmetadata',seekToRequest,{{once:true}});
}}
frame();
</script>
{editor_code}
</body></html>"""


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="audio-following score player (HTML)")
    ap.add_argument("chords", help="out/<name>.chords.json")
    ap.add_argument("--voices", default=None)
    ap.add_argument("--no-voices", action="store_true", help="忽略自动发现的分轨候选")
    ap.add_argument("--materials", default=None)
    ap.add_argument("--struct", default=None)
    ap.add_argument("--localkeys", default=None, help="out/<name>.localkeys.json (intra-section key changes)")
    ap.add_argument("--audio", default=None)
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--px", type=float, default=PX_PER_SEC)
    ap.add_argument("--include-review", action="store_true", help="Embed the note and drum overview")
    ap.add_argument("--portable-editor", type=Path, help="Standalone HTML editor with embedded audio")
    ap.add_argument("--edit-at", type=float, default=0., help="Initial recording time for the standalone editor")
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

    doc = json.loads(src.read_text(encoding="utf-8"))
    vp, mp, sp = side(".voices.json", args.voices), side(".materials.json", args.materials), side(".struct.json", args.struct)
    lp = side(".localkeys.json", getattr(args, "localkeys", None))
    use_voices = args.voices or not args.no_voices
    voices = json.loads(vp.read_text(encoding="utf-8")) if use_voices and vp.exists() else {}
    mats = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
    struct = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
    loc = json.loads(lp.read_text(encoding="utf-8")) if lp.exists() else {}
    outdir = Path(args.outdir)
    name = src.name.replace(".chords.json", "")

    recorded_source = (doc.get("song") or {}).get("source_file")
    audio_src = Path(args.audio or recorded_source) if args.audio or recorded_source else None
    if audio_src is None or not audio_src.is_file():
        audio_src = find_audio(outdir, name)
    audio_rel = ensure_preview(audio_src, outdir, name) if audio_src else None
    if audio_rel is None and audio_src:
        audio_rel = Path(os.path.relpath(audio_src.resolve(), outdir.resolve())).as_posix()
    if args.portable_editor:
        if not audio_rel:
            ap.error("A recording is required for the standalone editor")
        audio_file = outdir / audio_rel
        mime = {".m4a": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav",
                ".flac": "audio/flac", ".ogg": "audio/ogg"}.get(audio_file.suffix.lower())
        if not mime:
            ap.error("The standalone editor requires an AAC, MP3, WAV, FLAC or Ogg preview")
        audio_rel = f"data:{mime};base64," + base64.b64encode(audio_file.read_bytes()).decode("ascii")

    overview, overview_css, evidence = None, "", ""
    if args.include_review:
        review = import_module("09_review")
        drums = review.load_review_drums(voices, vp.parent, outdir, name) if use_voices else []
        overview = review.build_html(doc, voices, mats, struct, review.PX_PER_SEC,
                                     drums=drums, embedded=True, lang=args.lang)
        overview_css = review.REVIEW_CSS
        try:
            evidence = score_review(src, doc, voices, bool(audio_rel), translator(language_for(args.lang)))
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            print(f"[{name}] score cross-check unavailable: {exc}", file=sys.stderr)
    outdir.mkdir(parents=True, exist_ok=True)
    from separation import source_id
    page = build_page(doc, voices, mats, struct, audio_rel, args.px, localkeys=loc,
                      review_html=overview, review_css=overview_css, lang=args.lang,
                      baseline_sha256=source_id(src), edit_at=args.edit_at if args.portable_editor else None,
                      evidence_html=evidence)
    out = args.portable_editor or outdir / f"{name}.player.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    audio_label = "embedded" if args.portable_editor else audio_rel
    print(f"[{name}] -> {out}  audio={audio_label}")


if __name__ == "__main__":
    main()
