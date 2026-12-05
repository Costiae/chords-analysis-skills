#!/usr/bin/env python3
"""Step 3: chords-v1 json -> 分析用文本摘要(供 LLM 直接读,或人类快速浏览)。

用法: python 03_summarize.py <file.chords.json> [--section 30]
输出到 stdout:调性/统计概览 + 压缩后的和弦时间线(相同和弦连续段合并,
按 --section 秒分块展示)。
"""
import argparse, json, sys
from pathlib import Path
from i18n import add_language_argument, translator

if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def fmt(t):
    return f"{int(t // 60)}:{t % 60:05.2f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--section", type=float, default=30.0, help="Timeline block length in seconds")
    add_language_argument(ap)
    args = ap.parse_args()
    tr = translator(args.lang)
    doc = json.loads(Path(args.input).read_text(encoding="utf-8"))
    s, chords, hist = doc["song"], doc["chords"], doc["stats"]["chord_histogram"]

    print(f"# {s.get('title', Path(args.input).stem)}")
    print(tr("- Duration: {duration} | Engine: {engine} | Key: {key}",
             "- 时长: {duration} | 引擎: {engine} | 调性: {key}",
             duration=fmt(s.get("duration_sec") or 0), engine=s.get("engine"), key=s.get("key", "?")))
    if s.get("tempo_bpm"):
        print(f"- BPM: {s['tempo_bpm']}")
    print(tr("- Chords: {count} | Distinct labels: {labels}", "- 和弦数: {count} | 种类: {labels}",
             count=doc["stats"]["total_chords"], labels=len(hist)))
    print(tr("- Chords by duration", "- 和弦分布(按时长)") + ": "
          + ", ".join(f"{k} {v}s" for k, v in hist.items()))

    # 和声节奏:每小节/每段和弦更换次数
    struct = doc.get("structure") or {}
    segments = struct.get("segments") or []
    for change in struct.get("meter_map") or []:
        print(f"- {tr('Meter', '拍号')} {fmt(change['time'])} · m{change['bar']} · "
              f"{change['numerator']}/{change['denominator']}")
    for change in s.get("key_changes") or []:
        print(f"- {tr('Modulation candidate', '转调候选')} {fmt(change['time'])} · {change['from']} → {change['to']}")
    bars = [c.get("bar") for c in chords if c.get("bar")]
    if bars:
        from collections import Counter
        per_bar = Counter()
        for c in chords:
            if c.get("bar"):
                per_bar[c["bar"]] += 1
        n_bars = max(bars)
        avg = sum(per_bar.values()) / max(1, n_bars)
        print("\n" + tr("## Harmonic Rhythm", "## 和声节奏"))
        print(tr("- Measure coverage: 1–{bars} | Mean {average:.2f} chords/measure",
                 "- 覆盖小节: 1–{bars} | 平均 {average:.2f} 个和弦/小节", bars=n_bars, average=avg))
        dist = Counter(per_bar.values())
        dist_line = ", ".join(tr("{chords} chords/measure × {bars}", "{chords} 和弦/小节 × {bars} 小节",
                                 chords=k, bars=v) for k, v in sorted(dist.items()))
        print(f"- {tr('Distribution', '分布')}: {dist_line}")
    if segments:
        print("\n" + tr("## Harmonic Rhythm by Section", "## 段落和声节奏(模型分段)"))
        for seg in segments:
            seg_chords = [c for c in chords if seg["start"] <= c["start"] < seg["end"]]
            if not seg_chords or all(c["label"] == "N" for c in seg_chords):
                continue
            dur = seg["end"] - seg["start"]
            # 段内和弦更换次数(连续相同合并后)
            changes = 1
            for a, b in zip(seg_chords, seg_chords[1:]):
                if a["label"] != b["label"]:
                    changes += 1
            print(f"- {seg['label']:<7} {fmt(seg['start'])}-{fmt(seg['end'])} "
                  f"({dur:.0f}s): " + tr("{count} changes, {rate:.1f}/min, mean {seconds:.1f}s/chord",
                                        "{count} 次更换，{rate:.1f} 个/分钟，平均 {seconds:.1f}s/和弦",
                                        count=changes, rate=changes * 60 / dur, seconds=dur / changes))

    # 连续相同和弦合并
    merged = []
    for c in chords:
        if merged and merged[-1]["label"] == c["label"]:
            merged[-1]["end"] = c["end"]
        else:
            merged.append(dict(c))

    print("\n" + tr("## Chord Timeline (merged, {count} spans)", "## 和弦时间线(合并重复,共 {count} 段)",
                     count=len(merged)))
    cur_block, block_start = None, None
    for c in merged:
        blk = int(c["start"] // args.section)
        if blk != cur_block:
            if cur_block is not None:
                print()
            print(f"[{fmt(blk * args.section)}]")
            cur_block, block_start = blk, True
        print(f"  {fmt(c['start'])}-{fmt(c['end'])}  {c['label']}")
    print()


if __name__ == "__main__":
    main()
