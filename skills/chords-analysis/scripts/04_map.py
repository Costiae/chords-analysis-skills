#!/usr/bin/env python3
"""Step 4: 生成小节级和声地图 + 进行模式挖掘。

把 chords-v1 变成人和 LLM 都能直接读的结构化地图:
  - 小节网格:每小节的拍位和弦(合并同小节重复)
  - 段落摘要:每段的进行链(去重)、终止式、局部调性
  - 进行挖掘:统计重复出现的和弦 n-gram(2-6 和弦),标注出现位置
  - 罗马数字:按段落调性把和弦转成级数

用法:
  python 04_map.py out/<name>.chords.json [--outdir out] [--top-ngrams 8]
输出: out/<name>.map.md  +  stdout
"""
import argparse, json, sys
from collections import defaultdict
from importlib import import_module
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import harmony as H
from i18n import add_language_argument, translator

ROMAN = ["I", "bII", "II", "bIII", "III", "IV", "bV", "V", "bVI", "VI", "bVII", "VII"]
# 小调:自然三音在 3,导音在 11;7 必须是 V(旧表从 6 开始整体错位一格)
ROMAN_MINOR = ["I", "bII", "II", "III", "#III", "IV", "#IV", "V",
               "bVI", "VI", "bVII", "VII"]


def roman(numeral_key: str, label: str) -> str:
    """和弦 -> 级数标记(含转位与和弦性质)。"""
    if not label or label == "N":
        return "N"
    root_part = label.split("/")[0]
    root, qual = H.parse_label(root_part)
    if root is None:
        return "N"
    kroot, kmode = numeral_key.split(" ", 1)
    deg = (H.pc_index(root) - H.pc_index(kroot)) % 12
    table = ROMAN_MINOR if kmode == "minor" else ROMAN
    r = table[deg]
    # 小调惯用:自然小调的 v/III 等保留原级数,只标记性质
    minor_q = {"min", "min6", "min7", "min9", "min11", "min13", "minmaj7", "madd9"}
    if qual in minor_q:
        r = r.lower()
    suffix = ""
    if qual in ("maj7", "min7", "7", "hdim7", "dim7", "6", "min6"):
        suffix = {"maj7": "maj7", "min7": "7", "7": "7", "hdim7": "ø7",
                  "dim7": "°7", "6": "6", "min6": "6"}[qual]
    elif qual in ("9", "maj9", "min9", "11", "min11", "13", "maj13", "min13",
                  "7b9", "7#9", "7#11", "7b13", "7b5", "7#5", "aug7",
                  "maj7#11", "maj7#5", "add9", "madd9", "6/9", "7sus4"):
        suffix = {"min9": "9", "min11": "11", "min13": "13", "madd9": "add9",
                  "aug7": "+7"}.get(qual, qual)
    elif qual == "dim":
        suffix = "°"
    elif qual == "aug":
        suffix = "+"
    elif qual.startswith("sus"):
        suffix = qual.replace("sus", "sus")
    inv = label.split("/", 1)[1] if "/" in label else ""
    return f"{r}{suffix}" + (f"/{inv}" if inv else "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--top-ngrams", type=int, default=8)
    ap.add_argument("--min-ngram-len", type=int, default=2)
    ap.add_argument("--max-ngram-len", type=int, default=6)
    ap.add_argument("--combined", action="store_true", help="Write a single .analysis.md report")
    ap.add_argument("--local-keys", type=Path, help="Validated .localkeys.json for --combined")
    ap.add_argument("--materials", type=Path, help="Validated .materials.json for --combined")
    add_language_argument(ap)
    args = ap.parse_args()
    tr = translator(args.lang)
    if (args.local_keys or args.materials) and not args.combined:
        ap.error("--local-keys and --materials require --combined")

    if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    doc = json.loads(Path(args.input).read_text(encoding="utf-8-sig"))
    song = doc["song"]
    chords = doc["chords"]
    struct = doc.get("structure") or {}
    segments = struct.get("segments") or []
    meter_map = struct.get("meter_map") or []
    meter_review = struct.get("meter_review") or []
    key_changes = song.get("key_changes") or []

    def meter_label(change):
        return f"{change['numerator']}/{change['denominator']}"

    def time_label(t):
        return f"{int(t // 60)}:{t % 60:04.1f}"
    global_key = song.get("key") or "C major"

    def key_at(t):
        for s in segments:
            if s["start"] <= t < s["end"] and s.get("key"):
                return s["key"]
        return global_key

    def key_over_span(t0, t1):
        """按时间跨度取重叠最长的段落调性(避免边界前 0.1s 取错段)。"""
        best, best_ov = None, 0.0
        for s in segments:
            ov = min(s["end"], t1) - max(s["start"], t0)
            if ov > best_ov and s.get("key"):
                best, best_ov = s["key"], ov
        return best or key_at(t0)

    out = []
    if args.combined:
        out.append("<!-- chords-analysis:combined-report -->")
    title = tr("Music Analysis", "音乐分析") if args.combined else tr("Harmony Map", "和声地图")
    out.append(f"# {song.get('title', Path(args.input).stem)} — {title}")
    out.append("")
    meta = [tr("Key **{key}**", "调性 **{key}**", key=global_key)]
    if song.get("tempo_bpm"):
        meta.append(f"BPM {song['tempo_bpm']}")
    if meter_map:
        meta.append(" → ".join(meter_label(change) for change in meter_map))
    elif song.get("meter"):
        meta.append(f"{song['meter']}/4")
    if struct.get("segments"):
        meta.append(tr("Sections {count}", "{count} 段", count=len(segments)))
    out.append("- " + " · ".join(meta))
    if doc.get("ensemble"):
        e = doc["ensemble"]
        if "root_agreement" in e:
            out.append(tr(
                "- Root agreement {root_agreement:.1%} · Triad agreement {agreement:.1%} · "
                "Root disagreement {root_conflict_seconds:.1f}s · Same-root quality disagreement {quality_conflict_seconds:.1f}s",
                "- 根音一致 {root_agreement:.1%} · 和弦骨架一致 {agreement:.1%} · "
                "根音分歧 {root_conflict_seconds:.1f} 秒 · 同根音性质分歧 {quality_conflict_seconds:.1f} 秒",
                **e))
        else:
            out.append(tr("- Detector agreement {agreement:.1%} ({conflict_seconds}s in conflict)",
                          "- 识别一致率 {agreement:.1%}(冲突 {conflict_seconds}s)", **e))
    if doc.get("voices"):
        v = doc["voices"]
        out.append(tr("- Melody notes {melody} / Bass notes {bass} / Inversions {inversions}",
                      "- 旋律 {melody} 音 / 低音 {bass} 音 / 转位 {inversions}",
                      melody=v.get("melody_notes"), bass=v.get("bass_notes"), inversions=v.get("bass_inversions")))
    rc = doc.get("repeat_consistency") or {}
    if rc.get("repeat_groups") and rc.get("post_agreement") is not None:
        out.append(tr(
            "- Repeated-bar consistency {post:.1%} (pre-consensus {pre:.1%}, "
            "{groups} groups / {bars} bars, calibrated {adjusted} bars)",
            "- 重复小节一致率 {post:.1%}（校准前 {pre:.1%}，{groups} 组 / {bars} 小节，已校准 {adjusted} 小节）",
            post=rc["post_agreement"], pre=rc.get("pre_agreement", rc["post_agreement"]),
            groups=len(rc["repeat_groups"]), bars=rc.get("bars_in_groups", 0),
            adjusted=rc.get("bars_adjusted", 0)))
    out.append("")

    if meter_map or meter_review or key_changes:
        out.extend([tr("## Meter and Key Changes", "## 拍号与调性变化"), ""])
        sources = {"manual": tr("manual annotation", "手动标注"),
                   "beat_tracking": tr("beat tracking", "节拍模型"),
                   "activation_decode": tr("downbeat activation decoding", "下拍置信度解码")}
        for change in meter_map:
            source = sources.get(change["source"], change["source"])
            out.append(f"- {time_label(change['time'])} · m{change['bar']} · {meter_label(change)} ({source})")
        for item in meter_review:
            beats = item["observed_beats"]
            detail = (tr("{beats} observed beats", "该小节观测到 {beats} 拍", beats=beats)
                      if beats is not None else tr("beats and downbeats disagree", "拍点与下拍不一致"))
            out.append(f"- {time_label(item['time'])} · m{item['bar']} · "
                       + tr("Meter needs review ({detail})", "拍号待复核（{detail}）", detail=detail))
        for change in key_changes:
            margin = change.get("margin")
            detail = (tr(", score margin {margin:+.3f}", "，相对原调评分差 {margin:+.3f}", margin=margin)
                      if margin is not None else "")
            out.append(f"- {time_label(change['time'])} · " + tr(
                "Modulation candidate {old} → {new} (evidence through {end}, chord spans {count}{detail})",
                "转调候选 {old} → {new}（证据段至 {end}，{count} 个和弦区间{detail}）",
                old=change["from"], new=change["to"], end=time_label(change["evidence_end"]),
                count=change["chords"], detail=detail))
        out.append("")

    # ---- 小节网格 ----
    bars = [c for c in chords if c.get("bar")]
    if bars:
        out.append(tr("## Measure Grid (Chords and Roman Numerals)", "## 小节网格(每小节和弦 · 级数)"))
        out.append("")
        by_bar = defaultdict(list)
        for c in chords:
            if c.get("bar"):
                by_bar[c["bar"]].append(c)
        cur_seg = None
        for b in sorted(by_bar):
            cs = by_bar[b]
            seg = cs[0].get("section")
            if seg != cur_seg:
                k = key_at(cs[0]["start"])
                out.append("")
                out.append(f"**{seg}** · {k}")
                out.append("")
                cur_seg = seg
            # 小节内和弦(去重相邻重复)
            labels = []
            for c in cs:
                if not labels or labels[-1] != c["label"]:
                    labels.append(c["label"])
            k = key_at(cs[0]["start"])
            rome = " → ".join(roman(k, l) for l in labels)
            conf = " ⚠️" if any(c.get("confidence") == "conflict" for c in cs) else ""
            out.append(f"- m{b:>3}: {' | '.join(labels)}   [{rome}]{conf}")
        out.append("")

    # ---- 段落摘要 ----
    if segments:
        out.append(tr("## Harmony by Section", "## 段落和声摘要"))
        out.append("")
        for s in segments:
            if s["end"] - s["start"] < 0.5:
                continue
            seg_chords = [c for c in chords if s["start"] <= c["start"] < s["end"]]
            if not seg_chords or all(c["label"] == "N" for c in seg_chords):
                continue
            k = s.get("key") or key_at(s["start"])
            # 去重进行链(连续相同合并)
            chain = []
            for c in seg_chords:
                if not chain or chain[-1] != c["label"]:
                    chain.append(c["label"])
            rome = " → ".join(roman(k, l) for l in chain)
            dur = s["end"] - s["start"]
            rate = len(chain) / (dur / 60) if dur else 0
            kc = ""
            alt = next((c for c in s.get("key_candidates", []) if c["key"] != k), None)
            if alt:
                kc = tr(" (alternative {key} {score})", "（备选 {key} {score}）", **alt)
            out.append(f"### {s['label']} {int(s['start']//60)}:{s['start']%60:04.1f}–"
                       f"{int(s['end']//60)}:{s['end']%60:04.1f} · {k}{kc}")
            out.append(tr("- Harmony: {rome}", "- 和声: {rome}", rome=rome))
            out.append(tr("- Harmonic rhythm: {rate:.1f} chords/min, mean {seconds:.1f}s/chord",
                          "- 和声节奏: {rate:.1f} 和弦/分钟，平均 {seconds:.1f}s/和弦",
                          rate=rate, seconds=dur / len(chain)))
            out.append("")

    # ---- 进行挖掘(n-gram)----
    # 注意:去重后的序号不能拿去索引原始和弦列表(会错位,连带调性上下文出错)
    seq_items = []
    for c in chords:
        if not seq_items or seq_items[-1][0] != c["label"]:
            seq_items.append((c["label"], c["start"]))
    seq = [s[0] for s in seq_items]
    counts = defaultdict(list)
    for n in range(args.min_ngram_len, args.max_ngram_len + 1):
        for i in range(len(seq) - n + 1):
            gram = tuple(seq[i:i + n])
            if gram[0] == "N":
                continue
            counts[gram].append(i)
    ranked = sorted(((g, idx) for g, idx in counts.items() if len(idx) >= 2),
                    key=lambda x: (-len(x[1]), -len(x[0])))
    if ranked:
        out.append(tr("## Recurring Progressions", "## 重复进行(自动挖掘)"))
        out.append("")
        out.append(tr("| Count | Length | Progression | Roman numerals | First occurrence |",
                      "| 次数 | 长度 | 进行 | 罗马数字 | 首次出现 |"))
        out.append("|---|---|---|---|---|")
        for gram, idxs in ranked[:args.top_ngrams]:
            i0 = idxs[0]
            t = seq_items[i0][1]
            t_end = seq_items[i0 + len(gram)][1] if i0 + len(gram) < len(seq_items) \
                else chords[-1]["end"]
            k = key_over_span(t, t_end)
            out.append(f"| {len(idxs)} | {len(gram)} | {' → '.join(gram)} | "
                       f"{' → '.join(roman(k, g) for g in gram)} | "
                       f"{int(t//60)}:{t%60:04.1f} |")
        out.append("")

    if args.local_keys:
        local = json.loads(args.local_keys.read_text(encoding="utf-8-sig"))
        if local.get("schema") != "localkeys-v1":
            ap.error("expected localkeys-v1")
        render_keys = import_module("06_local_keys").build_md
        out.append(render_keys(song, local["breaks"], local["events"],
                               window=local["window"], hop=local["hop"],
                               threshold=local["threshold"], combined=True, lang=args.lang))
    if args.materials:
        materials = json.loads(args.materials.read_text(encoding="utf-8-sig"))
        if materials.get("schema") != "materials-v1":
            ap.error("expected materials-v1")
        if materials["materials"]:
            render_materials = import_module("07_sections").build_md
            out.append(render_materials(song, materials["segments"], materials["materials"],
                                        materials["pre_chorus_candidates"], combined=True, lang=args.lang))

    if args.combined and rc.get("repeat_groups"):
        out.append(tr("## Repeated-Bar Consistency", "## 重复小节一致性校验"))
        out.append("")
        out.append(tr(
            "Acoustically matched bars (verified by mean-centered harmonic, bass, and octave CQT profiles) "
            "are reconciled per beat slot so identical measures do not drift across window boundaries.",
            "对声学高度一致的重复小节（综合去均值和声、低音与八度 CQT 特征，避免误并改配和声），"
            "按拍位做加权共识校准，消除滑窗边缘和阈值抖动导致的前后矛盾。"))
        out.append("")
        out.append(tr("| Group | Matched bars | Min H / B sim | Consensus | Calibrated bars |",
                      "| 重复组 | 匹配小节 | 最低和声/低音相似度 | 共识和弦 | 已校准小节 |"))
        out.append("|---|---|---|---|---|")
        for grp in rc["repeat_groups"]:
            bar_str = ", ".join(f"m{b}" for b in grp["bars"])
            adj = ", ".join(f"m{b}" for b in grp.get("adjusted_bars") or []) or "—"
            cons = " → ".join(grp.get("consensus") or ["—"])
            out.append(f"| {grp['id']} | {bar_str} | {grp['min_harm_sim']:.2f} / {grp['min_bass_sim']:.2f} | "
                       f"{cons} | {adj} |")
        out.append("")
        rem = rc.get("remaining_conflicts") or []
        if rem:
            out.append(tr("### Unresolved Repeat Disagreements", "### 尚未收敛的重复小节分歧"))
            out.append("")
            for item in rem:
                obs = ", ".join(f"m{k}={v}" for k, v in (item.get("observed") or {}).items())
                out.append(f"- {item['group']} · beat {item['beat']} (share {item['consensus_share']:.0%}): {obs}")
            out.append("")

    if args.combined and doc.get("timeline_edit"):
        edit = doc["timeline_edit"]
        manual_count = sum(c.get("confidence") == "manual" for c in chords)
        out.append(tr("## Manual Timeline Edits", "## 手动时间轴修订"))
        out.append("")
        out.append(tr("Revision {revision} · {count} edited clips", "修订 {revision} · {count} 个手动片段",
                      revision=edit["revision"], count=manual_count))
        out.append("")

    if args.combined and doc.get("review_revision"):
        out.append(tr("## Review Draft", "## 和声复核稿"))
        out.append("")
        out.append(str(doc["review_revision"]["id"]))
        out.append("")
        decisions = {"apply": tr("Projected", "已写入复核稿"),
                     "keep": tr("Retained", "保留"), "unresolved": tr("Unresolved", "待定")}
        for case in doc.get("review_cases", []):
            out.append(f"- {case['start']:.3f}–{case['end']:.3f} s · {decisions[case['status']]} · "
                       f"{case['judgment']}")
        out.append("")

    if args.combined:
        out.append(tr("## Cross-verification", "## 跨产物复核"))
        out.append("")
        out.append(tr(
            "For each conclusion under review, compare aligned engine votes, bass, melody and transcribed notes. "
            "Use material groups to locate another performance of the phrase. Cite the recording window, "
            "supporting observations, competing explanation and remaining uncertainty. "
            "Copied bass notes and generated harmony share their upstream evidence.",
            "复核每个结论时，对照同一时段的引擎投票、低音、旋律和转写音符，用材料分组寻找同句的另一次演奏。"
            "引用原曲时间窗、支持观测、竞争解释和未决字段。复用的低音与生成的伴奏须追溯到上游。"))
        out.append("")
        out.append("`cross_verify.py <track.chords.json> START END [--pitches MIDI ...] [--align-repeats]`")
        disputed = [c for c in chords if c.get("confidence") == "conflict"]
        if disputed:
            sample = max(disputed, key=lambda c: (c["end"] - c["start"]) * c.get("conflict_share", 1))
            out.append("")
            out.append(tr("Suggested interval", "可先复核的区间") +
                       f" · {sample['start']:.3f}–{sample['end']:.3f} s · {sample['label']}")
        out.append("")

    text = "\n".join(out)
    suffix = "analysis" if args.combined else "map"
    from pipeline_io import atomic_write_text
    dest = Path(args.outdir) / f"{Path(args.input).stem.removesuffix('.chords')}.{suffix}.md"
    atomic_write_text(dest, text)
    print(text)
    print(f"\n-> {dest}")


if __name__ == "__main__":
    main()
