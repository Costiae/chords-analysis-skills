#!/usr/bin/env python3
"""Step 4e: 把分析结果写成可演奏的谱(MusicXML + 带速度表的 MIDI)。

为什么需要这一步
----------------
01e 产出的 MIDI 只是"音符事件":固定 120 BPM、没有拍号、没有小节、没有量化。
它不能当谱用——导入 DAW 或 MuseScore 会整体错位。

本脚本用已有的结构信息(tempo curve / downbeats / meter / key / sections)
把音符落到小节网格上,输出:

  <name>.lead.musicxml   主旋律 + 和弦符号 + 段落标记(功能谱)
  <name>.score.musicxml  主旋律 + 低音 + 由和弦符号生成的和声(三声部总谱骨架)
  <name>.score.mid       带速度表/拍号的 MIDI(可导入 DAW)
  <name>.score.json      量化与清理的统计(可核对)

三声部里,旋律与低音来自音频转写,和声声部是**由和弦符号生成的**
(part 名明确标注 generated),不是从音频里"听"出来的——这样人一眼能看出
哪些是识别结果、哪些是推导结果。

依赖: music21(缺失时只写 MIDI,不写 XML)
用法:
  python 08_score.py out/<name>.chords.json [--voices ...] [--materials ...]
                     [--outdir out] [--no-harmony-part]
"""
import argparse
from fractions import Fraction
import json
import math
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from i18n import add_language_argument, translator
from performance_midi import check_score_midi, read_performance_notes, write_note_midi
from rhythm_snap import upper_attack_groups
from score_context import (QUALITY_TO_M21, add_harmony_context, add_key_context, key_positions,
                           split_label, write_score_xml)
from score_grid import Grid, QUANT, insert_tied_duration, playback_tempos, tempo_marks
from transcription_score import TRANSCRIPTION_SUFFIX, time_grid

MELODY_RANGE = (48, 84)   # C3..C6,人声/主旋律的合理音域
BASS_RANGE = (23, 60)     # B0..C4(五弦贝斯低 B 也保留)
HARMONY_RANGE = (48, 72)  # 生成和声的排列音域(C3..C5)

M21_EXT_INTERVALS = {
    "9": [0, 4, 7, 10, 2], "maj9": [0, 4, 7, 11, 2], "min9": [0, 3, 7, 10, 2],
    "11": [0, 4, 7, 10, 2, 5], "min11": [0, 3, 7, 10, 2, 5],
    "13": [0, 4, 7, 10, 2, 9], "maj13": [0, 4, 7, 11, 2, 9],
    "min13": [0, 3, 7, 10, 2, 9],
    "7b9": [0, 4, 7, 10, 1], "7#9": [0, 4, 7, 10, 3],
    "7#11": [0, 4, 7, 10, 6], "7b13": [0, 4, 7, 10, 8],
    "7b5": [0, 4, 6, 10], "7#5": [0, 4, 8, 10], "aug7": [0, 4, 8, 10],
    "maj7#11": [0, 4, 7, 11, 6], "maj7#5": [0, 4, 8, 11],
    "add9": [0, 4, 7, 2], "madd9": [0, 3, 7, 2], "6/9": [0, 4, 7, 9, 2],
    "7sus4": [0, 5, 7, 10],
}


def pc_of(name):
    base = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
    v = base[name[0].upper()]
    for ch in name[1:]:
        if ch in "#♯":
            v += 1
        elif ch in "b♭":
            v -= 1
    return v % 12


# ---------------------------------------------------------------- 音高清理

def fold_into(midi, lo, hi):
    while midi > hi:
        midi -= 12
    while midi < lo:
        midi += 12
    return midi


def transcription_melody(document, source_sha256, attack_grid=None):
    """Find an upper-line candidate in notes belonging to the same recording."""
    if document.get("schema") != "transcription-v1":
        return {}
    digest = document.get("source_sha256")
    if source_sha256 and digest and source_sha256 != digest:
        print("Ignored melody candidate from a different recording", file=sys.stderr)
        return {}

    tracks = {}
    for event in document.get("notes") or []:
        start, end, pitch = (event.get(k) for k in ("start", "end", "midi"))
        velocity = event.get("velocity", 1.0)
        if (type(pitch) is int and 0 <= pitch <= 127
                and all(isinstance(v, (int, float)) and math.isfinite(v) for v in (start, end, velocity))
                and 0 <= start < end):
            tracks.setdefault(event.get("stem", "mix"), []).append(
                {"start": start, "end": end, "midi": pitch, "velocity": velocity})
    for stem in ("vocals", "mix", "piano", "guitar", "other"):
        events = tracks.get(stem, [])
        if stem == "vocals":
            notes = events
        elif attack_grid is not None:
            groups = upper_attack_groups(events, attack_grid, attack_grid.triplet_beats(events))
            notes = [max(group, key=lambda note: (note["midi"], note["velocity"])) for group in groups]
        else:
            notes = upper_line(events)
        if notes:
            return {"notes": notes, "rhythm_notes": events, "source": f"transcription-{stem}"}
    return {}


def upper_line(events):
    """Select upper attacks while rejecting weak octave duplicates and inner notes."""
    groups = []
    for note in sorted(events, key=lambda event: event["start"]):
        if not groups or note["start"] - groups[-1][0]["start"] > 0.045:
            groups.append([])
        groups[-1].append(note)

    line = []
    for group in groups:
        strongest = max(note["velocity"] for note in group)
        candidates = (note for note in group if note["midi"] >= 60
                      and note["velocity"] >= max(0.35, 0.6 * strongest)
                      and note["end"] - note["start"] >= 0.06)
        for note in sorted(candidates, key=lambda event: (event["midi"], event["velocity"]), reverse=True):
            if any(lower["midi"] < note["midi"]
                   and (note["midi"] - lower["midi"]) % 12 == 0
                   and note["velocity"] < lower["velocity"] * 0.8 for lower in group):
                continue
            if line and note["midi"] < line[-1]["midi"] and note["start"] + 0.07 < line[-1]["end"]:
                continue
            line.append(note)
            break
    return line


def clean_notes(notes, lo, hi, grid, mono=True, continuity=True, triplets=()):
    """音域折返 + 八度连续性修正 + 单声部化 + 量化。"""
    items = []
    for n in notes:
        m = fold_into(int(n["midi"]), lo, hi)
        items.append({"start": float(n["start"]), "end": float(n["end"]),
                      "midi": m, "orig": int(n["midi"]), "velocity": n.get("velocity")})
    items.sort(key=lambda n: (n["start"], -n["midi"]))

    # 八度连续性:相邻音跳超过一个八度时,尝试把当前音移 ±12 靠近前一个。
    # 低音层已经在 bass.py 里做过谐波复核,这里关闭,避免把真实的低音跳进改错。
    if continuity:
        prev = None
        for n in items:
            if prev is not None and abs(n["midi"] - prev) > 12:
                for cand in (n["midi"] - 12, n["midi"] + 12):
                    if lo <= cand <= hi and abs(cand - prev) < abs(n["midi"] - prev):
                        n["midi"] = cand
                        break
            prev = n["midi"]

    # 单声部化(旋律/低音都是单声部):重叠处截断前一个音
    if mono:
        out = []
        for n in items:
            if out and n["start"] < out[-1]["end"] - 1e-4:
                out[-1]["end"] = max(out[-1]["start"], n["start"])
                if out[-1]["end"] - out[-1]["start"] < 0.03:
                    out.pop()
            out.append(n)
        items = out

    # 量化
    q = []
    for n in items:
        span = grid.note_span(n["start"], n["end"], triplets)
        if span is None:
            continue
        s, e = span
        if grid.bar_of(s) >= grid.bars:
            continue
        q.append({"pos": s, "end": e, "midi": n["midi"], "orig": n["orig"], "velocity": n["velocity"]})
    q.sort(key=lambda n: n["pos"])
    # 量化后可能有两音落到同一格(0.24s 与 0.26s 都变成 0.25),重叠会让
    # MusicXML 的小节长度超界(同一 voice 里时值相加)。量化后再单声部化一次。
    if mono:
        fixed = []
        for n in q:
            if fixed and n["pos"] < fixed[-1]["end"] - 1e-9:
                fixed[-1]["end"] = n["pos"]
                if fixed[-1]["end"] <= fixed[-1]["pos"]:
                    fixed.pop()
            fixed.append(n)
        q = fixed
    return q


# ---------------------------------------------------------------- 和声

def chord_pitches(label, lo, hi):
    """由和弦符号生成一个可读的排列(根音在低音区,其余音挤在 lo..hi)。"""
    root, qual, bass = split_label(label)
    r = pc_of(root)
    quality = QUALITY_TO_M21.get(qual, "")
    intervals = {
        "": [0, 4, 7], "m": [0, 3, 7], "dim": [0, 3, 6], "aug": [0, 4, 8],
        "maj7": [0, 4, 7, 11], "m7": [0, 3, 7, 10], "7": [0, 4, 7, 10],
        "m7b5": [0, 3, 6, 10], "dim7": [0, 3, 6, 9],
        "sus2": [0, 2, 7], "sus4": [0, 5, 7], "6": [0, 4, 7, 9],
        "m6": [0, 3, 7, 9], "mMaj7": [0, 3, 7, 11],
    }
    intervals.update(M21_EXT_INTERVALS)
    pcs = [(r + i) % 12 for i in intervals.get(quality, [0, 4, 7])]

    # 把音级排到 lo..hi 区间,根音尽量低
    pitches = []
    for pc in pcs:
        p = lo + ((pc - lo) % 12)
        while p < lo:
            p += 12
        pitches.append(p)
    pitches = sorted(set(pitches))
    if bass:
        bp = pc_of(bass)
        b = 36 + ((bp - 36) % 12)
        pitches = [b] + [p for p in pitches if p % 12 != bp]
    return pitches


# ---------------------------------------------------------------- 写谱

def build_score(doc, voices, materials, struct=None, with_harmony=True, stats=None,
                transcription=None, timing=None, midi_first=False, *, lang=None):
    from music21 import chord, clef, metadata, meter, note, stream

    st = struct or doc.get("structure") or {}
    song = doc.get("song") or {}
    chords = [c for c in (doc.get("chords") or []) if c["label"] != "N"]
    if not doc.get("chords"):
        return None
    end_time = max(c["end"] for c in doc["chords"])
    downbeats = st.get("downbeats")
    downbeats = downbeats if isinstance(downbeats, list) else []
    grid = Grid(downbeats, st.get("meter"), end_time,
                bpm=st.get("bpm"), meter_map=st.get("meter_map"), beats=st.get("beats"),
                reviewed_triplet_beats=st.get("reviewed_triplet_beats") or ())
    beat_times = st.get("beats")
    structure = {**st, "downbeats": downbeats,
                 "beats": beat_times if isinstance(beat_times, list) else []}
    if midi_first or structure.get("pickup"):
        grid = time_grid(structure, end_time, 120, 4)

    voice_melody = voices.get("melody") or {}
    melody_notes = voice_melody.get("notes") or []
    bass_notes = ((voices.get("bass") or {}).get("notes") or [])
    melody_triplets = grid.triplet_beats(melody_notes)
    melody = clean_notes(melody_notes, *MELODY_RANGE, grid, triplets=melody_triplets)
    melody_source = (voice_melody.get("source") or "voices") if melody else None
    melody_from_midi = False
    if (not melody or midi_first) and transcription:
        attack_grid = grid if midi_first and "upper_attack_connection" in st else None
        candidate = transcription_melody(transcription, song.get("source_sha256"), attack_grid)
        if candidate:
            melody_notes = candidate["notes"]
            melody_source = candidate["source"]
            if downbeats and min(n["start"] for n in melody_notes) < grid.start:
                grid = time_grid(structure, end_time, 120, 4)
            melody_triplets = grid.triplet_beats(candidate["rhythm_notes"])
            melody = clean_notes(melody_notes, 0, 127, grid, continuity=False, triplets=melody_triplets)
            melody_from_midi = midi_first and bool(melody)
    bass_triplets = grid.triplet_beats(bass_notes)
    bass = clean_notes(bass_notes, *BASS_RANGE, grid, continuity=False, triplets=bass_triplets)
    required = [n["end"] for n in melody + bass]
    if with_harmony:
        for c in chords:
            start = grid.quant(max(c["start"], grid.start) if grid.pickup_padding else c["start"])
            if start is not None:
                end = grid.quant(c["end"])
                if end is not None:
                    required.append(max(start + Fraction(1, grid.subdivisions(math.floor(start))), end))
    if required:
        grid.ensure_position(max(required))
    if timing is not None:
        timing["audio_map"] = grid.recording_timeline(grid.bars)
        timing["midi_start_q"] = grid.pickup_padding
        timing["grid"] = grid
        timing["notes"] = []

    if stats is not None:
        stats.update({
            "bars": grid.bars,
            "grid_start_sec": round(grid.start, 3),
            "melody_input": len(melody_notes),
            "melody_used": len(melody),
            "melody_source": melody_source if melody else None,
            "melody_from_performance_midi": melody_from_midi,
            "melody_triplet_beats": sorted(melody_triplets),
            "melody_dropped": len(melody_notes) - len(melody),
            "melody_octave_fixed": sum(1 for n in melody if n["midi"] != n["orig"]),
            "bass_input": len(bass_notes),
            "bass_used": len(bass),
            "bass_dropped": len(bass_notes) - len(bass),
            "bass_octave_fixed": sum(1 for n in bass if n["midi"] != n["orig"]),
            "chords_notated": len(chords),
        })

    score = stream.Score()
    caption = translator(lang)("Harmony Review Score", "分析总谱")
    score.metadata = metadata.Metadata(title=f"{song.get('title') or 'Music'} ({caption})")
    score.metadata.addContributor(metadata.Contributor(name="chords-analysis", role="arranger"))
    parts = []

    def new_part(name, clef_obj, program=None):
        p = stream.Part()
        p.partName = name
        p.insert(0, clef_obj)
        if program is not None:
            from music21 import instrument
            sound = instrument.instrumentFromMidiProgram(program)
            sound.partName = name
            p.insert(0, sound)
        return p

    mel_part = new_part("Melody candidate" if (melody_source or "").startswith("transcription-")
                        else "Melody (auto)", clef.TrebleClef(), 0)
    bass_part = new_part("Bass (auto)", clef.BassClef(), 33)
    parts = [mel_part, bass_part]

    # --- 每小节建容器
    def make_measures():
        ms = []
        for k, (n, d) in enumerate(grid.signatures):
            m = stream.Measure(number=k if grid.pickup_padding else k + 1)
            if not k:
                m.paddingLeft = grid.pickup_padding
            if not k or grid.signatures[k] != grid.signatures[k - 1]:
                m.insert(0, meter.TimeSignature(f"{n}/{d}"))
            ms.append(m)
        return ms

    mel_measures = make_measures()
    bass_measures = make_measures()

    # --- 音符落谱(跨小节拆分 + 连音线)
    def add_pitched(measures, items, stem, is_chord=None, triplets=()):
        for it in items:
            s, e = it["pos"], it["end"]
            first = True
            while s < e - 1e-9:
                bar = grid.bar_of(s)
                bar_end = Fraction(grid.positions[bar + 1])
                seg_end = min(e, bar_end)
                off = s - Fraction(grid.positions[bar])
                ql = seg_end - s
                if ql <= 1e-9:
                    break
                n = (is_chord(it) if is_chord else note.Note(it["midi"]))
                n.quarterLength = ql
                if first and timing is not None:
                    timing["notes"].extend({
                        "start": s, "end": e, "midi": p.midi, "stem": stem,
                        "velocity": it["velocity"] if it.get("velocity") is not None else 0.7,
                    } for p in n.pitches)
                if it.get("velocity") is not None:
                    n.volume.velocity = max(1, min(127, round(127 * it["velocity"])))
                if is_chord is None and it["midi"] != it["orig"]:
                    n.style.color = "#c0392b"     # 红=被八度修正
                insert_tied_duration(measures[bar], off, n, incoming=not first,
                                     outgoing=seg_end < e - 1e-9,
                                     triplet_offsets=grid.triplets_in_bar(bar, triplets))
                s = seg_end
                first = False

    add_pitched(mel_measures, melody, "melody", triplets=melody_triplets)
    add_pitched(bass_measures, bass, "bass", triplets=bass_triplets)

    add_harmony_context(mel_measures, grid, doc, materials)

    for measure, marks in zip(mel_measures, tempo_marks(grid, grid.bars)):
        for offset, mark in marks:
            measure.insert(offset, mark)

    # --- 生成的和声声部
    if with_harmony:
        harm_part = new_part("Harmony (generated from symbols)", clef.TrebleClef(), 1)
        parts.append(harm_part)
        h_measures = make_measures()
        items = []
        for c in chords:
            s = grid.quant(max(c["start"], grid.start) if grid.pickup_padding else c["start"])
            end = grid.quant(c["end"])
            if s is None or end is None:
                continue
            e = max(s + Fraction(1, grid.subdivisions(math.floor(s))), end)
            if items and s < items[-1]["end"] - 1e-9:
                items[-1]["end"] = s
                if items[-1]["end"] - items[-1]["pos"] < 1.0 / QUANT - 1e-9:
                    items.pop()
            items.append({"pos": s, "end": e, "label": c["label"]})
        add_pitched(h_measures, items, "harmony",
                    is_chord=lambda it: chord.Chord(chord_pitches(it["label"], *HARMONY_RANGE)))

    measure_sets = [mel_measures, bass_measures] + ([h_measures] if with_harmony else [])
    keys = key_positions(doc, grid, grid.bars)
    for index, measures in enumerate(measure_sets):
        add_key_context(measures, grid, keys, show_text=index == 0)

    for part, ms in zip(parts, measure_sets):
        for bar, m in enumerate(ms):
            part.insert(grid.positions[bar] - grid.pickup_padding, m)

    # Fill gaps on the same exact beat grid as the notes.
    rhythms = [melody_triplets, bass_triplets] + ([()] if with_harmony else [])
    for ms, triplets in zip(measure_sets, rhythms):
        for bar, m in enumerate(ms):
            offsets = grid.triplets_in_bar(bar, triplets)
            cursor = Fraction(0)
            for item in list(m.notesAndRests):
                if item.quarterLength <= 0:
                    continue
                start = Fraction(item.offset)
                if start > cursor:
                    insert_tied_duration(m, cursor, note.Rest(quarterLength=start - cursor),
                                         triplet_offsets=offsets)
                cursor = max(cursor, start + Fraction(item.quarterLength))
            end = grid.bar_quarters(bar)
            if cursor < end:
                insert_tied_duration(m, cursor, note.Rest(quarterLength=end - cursor),
                                     triplet_offsets=offsets)
    score.insert(0, parts[0])
    for p in parts[1:]:
        score.insert(0, p)
    return score


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="write MusicXML + tempo-mapped MIDI")
    ap.add_argument("chords", help="out/<name>.chords.json")
    ap.add_argument("--voices", default=None)
    ap.add_argument("--no-voices", action="store_true", help="忽略自动发现的分轨候选")
    transcription_args = ap.add_mutually_exclusive_group()
    transcription_args.add_argument("--transcription", type=Path, help="音符转写 JSON，用作旋律候选")
    transcription_args.add_argument("--no-transcription", action="store_true", help="不使用音符转写候选")
    ap.add_argument("--performance-midi", type=Path, help="从同一录音的经核对 MIDI 提取旋律")
    ap.add_argument("--materials", default=None)
    ap.add_argument("--struct", default=None, help="out/<name>.struct.json (downbeats list)")
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--audio", type=Path, help="Original recording for the score player")
    ap.add_argument("--no-harmony-part", action="store_true")
    ap.add_argument("--no-pdf", action="store_true", help="Skip the PDF previews")
    ap.add_argument("--musescore-bin", help="MuseScore Studio executable for PDF previews")
    add_language_argument(ap)
    args = ap.parse_args()
    tr = translator(args.lang)

    src = Path(args.chords)
    if not src.exists():
        print(f"not found: {src}", file=sys.stderr)
        sys.exit(1)
    voices_p = Path(args.voices) if args.voices else src.with_name(
        src.name.replace(".chords.json", ".voices.json"))
    mat_p = Path(args.materials) if args.materials else src.with_name(
        src.name.replace(".chords.json", ".materials.json"))
    struct_p = Path(args.struct) if args.struct else src.with_name(
        src.name.replace(".chords.json", ".struct.json"))
    doc = json.loads(src.read_text(encoding="utf-8"))
    use_voices = (args.voices or not args.no_voices) and voices_p.exists()
    voices = json.loads(voices_p.read_text(encoding="utf-8")) if use_voices else {}
    name = src.name.removesuffix(".chords.json")
    transcription_path = args.transcription or src.with_name(f"{name}{TRANSCRIPTION_SUFFIX}")
    transcription = None
    if not args.no_transcription and (args.transcription or transcription_path.is_file()):
        transcription = json.loads(transcription_path.read_text(encoding="utf-8-sig"))
    mats = json.loads(mat_p.read_text(encoding="utf-8")) if mat_p.exists() else {}
    struct = json.loads(struct_p.read_text(encoding="utf-8")) if struct_p.exists() else {}
    # chords.json 里的 downbeats 只是数量;真正的下拍时间序列在 struct.json
    merged = dict(doc.get("structure") or {})
    for k in ("downbeats", "beats", "tempo_curve", "tempo_range", "bpm", "meter", "meter_map",
              "pickup", "reviewed_triplet_beats", "upper_attack_connection"):
        if k in struct:
            merged[k] = struct[k]
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    try:
        import music21  # noqa: F401
    except Exception as e:
        print(f"music21 unavailable ({type(e).__name__}); skip MusicXML", file=sys.stderr)
        sys.exit(2)

    try:
        score_stats = {}
        timing = {}
        if args.performance_midi:
            if not transcription:
                ap.error("--performance-midi requires the matching transcription JSON")
            grid = time_grid(struct, 0, 120, 4, engrave_pickup=False)
            transcription = read_performance_notes(args.performance_midi, transcription, grid.start)
        score = build_score(doc, voices, mats, struct=merged,
                            with_harmony=not args.no_harmony_part,
                            stats=score_stats, transcription=transcription, timing=timing,
                            midi_first=bool(args.performance_midi), lang=args.lang)
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"score build failed: {e}", file=sys.stderr)
        sys.exit(1)

    lead_path = outdir / f"{name}.lead.musicxml"
    full_path = outdir / f"{name}.score.musicxml"
    mid_path = outdir / f"{name}.score.mid"
    lead_mid_path = outdir / f"{name}.lead.mid"
    xml_files = []

    lead_caption = (tr("Lead Sheet · Melody Candidate", "功能谱 · 旋律候选")
                    if (score_stats.get("melody_source") or "").startswith("transcription-")
                    else tr("Lead Sheet", "功能谱"))
    grid = timing["grid"]

    def export_notation_pair(notation, xml_path, midi_path, notes):
        with TemporaryDirectory(dir=outdir) as work:
            xml = Path(work) / xml_path.name
            midi = Path(work) / midi_path.name
            write_score_xml(notation, xml, grid.pickup_padding, positions=grid.positions,
                            tempos=playback_tempos(grid, grid.bars))
            write_note_midi(midi, notes, grid, doc, score_bars=grid.bars)
            check_score_midi(xml, midi, grid.pickup_padding)
            xml.replace(xml_path)
            midi.replace(midi_path)

    if score_stats.get("melody_used"):
        try:
            from music21 import metadata, stream
            lead = stream.Score()
            title = doc.get("song", {}).get("title") or name
            lead.metadata = metadata.Metadata(title=f"{title} ({lead_caption})")
            lead.metadata.addContributor(metadata.Contributor(name="chords-analysis", role="arranger"))
            lead.insert(0, score.parts[0])
            export_notation_pair(lead, lead_path, lead_mid_path,
                                 [n for n in timing["notes"] if n["stem"] == "melody"])
            xml_files.append(lead_path)
        except Exception as e:
            print(f"lead export failed: {e}", file=sys.stderr)
    else:
        print(f"[{name}] " + tr("Lead sheet skipped: no engravable melody notes.",
                                "功能谱跳过，缺少可记谱的旋律音符"), file=sys.stderr)

    try:
        export_notation_pair(score, full_path, mid_path, timing["notes"])
        xml_files.append(full_path)
    except Exception as e:
        print(f"score export failed: {e}", file=sys.stderr)
        sys.exit(1)

    st = merged
    # Mixed meters intentionally produce different lengths.
    lengths = []
    for p in score.parts:
        for m in p.getElementsByClass("Measure"):
            lengths.append(round(float(m.highestTime), 4))
    if lengths:
        score_stats["measure_len_min"] = min(lengths)
        score_stats["measure_len_max"] = max(lengths)
        score_stats["measures_uniform"] = (max(lengths) - min(lengths)) < 1e-6
        score_stats["measures_match_meter"] = all(
            abs(m.highestTime + m.paddingLeft - m.barDuration.quarterLength) < 1e-6
            for p in score.parts for m in p.getElementsByClass("Measure"))
    summary = {
        "schema": "score-v1",
        "bars": score_stats["bars"],
        "meter": st.get("meter"),
        "meter_map": st.get("meter_map") or [],
        "quantization": f"1/{QUANT * 4} notes with detected eighth-note triplets",
        "parts": [p.partName for p in score.parts],
        "checks": score_stats,
        "files": [str(path) for path in (*xml_files, mid_path)],
    }
    from score_sheet import export_previews

    original = args.audio or Path(doc.get("song", {}).get("source_file") or "")
    original = original if original.is_file() else None
    for xml, midi, caption in ((lead_path, lead_mid_path, lead_caption),
                               (full_path, mid_path, tr("Harmony Review Score", "和声分析示意谱"))):
        if xml not in xml_files:
            continue
        files = export_previews(xml, midi=midi if midi.is_file() else None,
                                audio=original, audio_map=timing["audio_map"], midi_start_q=timing["midi_start_q"],
                                title=f"{name} · {caption}", recording_name=name,
                                pdf=not args.no_pdf, musescore_bin=args.musescore_bin, lang=args.lang)
        summary["files"].extend(str(path) for path in files)
    if lead_path in xml_files:
        summary["files"].append(str(lead_mid_path))
    (outdir / f"{name}.score.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{name}] {summary['bars']} bars, parts={summary['parts']}")
    if lead_path in xml_files:
        print(f"  -> {lead_path}")
    print(f"  -> {full_path}")
    print(f"  -> {mid_path}")


if __name__ == "__main__":
    main()
