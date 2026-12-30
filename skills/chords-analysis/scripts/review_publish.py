"""Publish a source-checked harmony review with audio, report, and scores."""
import argparse
import base64
from bisect import bisect_right
from collections import defaultdict
from html import escape
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from cross_verify import compare_occurrences, inspect, probe
from harmony import QUALITY_INTERVALS, canonical_quality, parse_label, pc_index
from separation import source_id


SCRIPTS = Path(__file__).resolve().parent


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, doc):
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def project(base, cases, beats, downbeats, revision):
    """Apply only explicitly selected, non-overlapping harmony spans."""
    result = dict(base, review_revision=revision, review_cases=cases)
    rows = base["chords"]
    duration = min(base["song"]["duration_sec"], max(row["end"] for row in rows))
    last_end = 0
    seen = set()

    def position(t):
        bar = bisect_right(downbeats, t + 1e-6)
        if not bar:
            return {"bar": None, "beat": None}
        downbeat = downbeats[bar - 1]
        return {"bar": bar, "beat": 1 + bisect_right(beats, t + 1e-6) - bisect_right(beats, downbeat + 1e-6)}

    for case in sorted(cases, key=lambda item: item["start"]):
        a, b = case["start"], case["end"]
        if not 0 <= a < b <= duration or case["id"] in seen:
            raise ValueError("Invalid review interval or duplicate ID")
        seen.add(case["id"])
        state = case["status"]
        if state not in {"apply", "keep", "unresolved"}:
            raise ValueError(f"Unknown review status: {state}")
        if state != "apply":
            continue
        if a < last_end:
            raise ValueError("Applied review intervals overlap")
        last_end = b
        label = case["label"]
        if label != "N":
            root, quality = parse_label(label)
            if canonical_quality(quality) not in QUALITY_INTERVALS:
                raise ValueError(f"Unsupported chord label: {label}")
            pc_index(root)
        touched = [row for row in rows if row["start"] < b and a < row["end"]]
        covered = sum(min(b, row["end"]) - max(a, row["start"]) for row in touched)
        if abs((b - a) - covered) > 1e-6:
            raise ValueError("Applied span requires continuous baseline coverage")
        # Preserve section, meter and key boundaries. Drop stale quality/conflict
        # fields and leave measured bass unspecified for the revised estimates.
        new = [dict(row) for row in rows if row not in touched]
        for row in touched:
            lo, hi = max(a, row["start"]), min(b, row["end"])
            if row["start"] < lo:
                new.append(dict(row, end=lo))
            kept = {k: row[k] for k in ("section", "key_context", "meter") if k in row}
            new.append(dict(kept, **position(lo), start=lo, end=hi, label=label,
                            confidence="review-draft", review_id=case["id"], bass_pc=None, bass_share=None))
            if hi < row["end"]:
                new.append(dict(row, **{**position(hi), "start": hi}))
        rows = sorted(new, key=lambda row: row["start"])
    hist = defaultdict(float)
    for row in rows:
        hist[row["label"]] += row["end"] - row["start"]
    hist = {label: round(duration, 1) for label, duration in sorted(hist.items(), key=lambda item: -item[1])}
    result.update(chords=rows, stats=dict(base.get("stats", {}), chord_histogram=hist,
                                         unique_labels=list(hist), total_chords=len(rows)))
    return result


def run(folder, *args):
    command = [sys.executable, "-W", "ignore", str(SCRIPTS / args[0]), *map(str, args[1:])]
    result = subprocess.run(command, cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if result.returncode:
        raise ValueError(f"{args[0]} failed:\n{result.stdout[-4000:]}")


def render(folder, source, name, analysis, grid_path, audio):
    folder.mkdir(parents=True)
    chords = Path(f"{name}.chords.json")
    write(folder / chords, analysis)
    original = source.name.removesuffix(".chords.json")
    for suffix in ("voices.json", "transcription.json"):
        item = source.with_name(f"{original}.{suffix}")
        if item.is_file() and read(item).get("source_sha256") == analysis["song"]["source_sha256"]:
            shutil.copyfile(item, folder / f"{name}.{suffix}")
    shutil.copyfile(grid_path, folder / f"{name}.struct.json")
    run(folder, "06_local_keys.py", chords, "--outdir", ".", "--json-only", "--lang", "zh-CN")
    run(folder, "07_sections.py", chords, "--outdir", ".", "--json-only", "--lang", "zh-CN")
    run(folder, "04_map.py", chords, "--outdir", ".", "--combined", "--lang", "zh-CN",
        "--local-keys", f"{name}.localkeys.json", "--materials", f"{name}.materials.json")
    run(folder, "08_score.py", chords, "--outdir", ".", "--audio", audio, "--no-pdf", "--lang", "zh-CN")
    run(folder, "11_player.py", chords, "--outdir", ".", "--audio", audio, "--lang", "zh-CN")


def excerpt(audio, a, b, path):
    subprocess.run(["ffmpeg", "-v", "error", "-ss", str(a), "-i", str(audio), "-t", str(b - a),
                    "-vn", "-c:a", "libmp3lame", "-q:a", "4", str(path)], check=True)


def copy_reference(bundle, folder, item):
    """Include model output on the recording clock for display and later review."""
    import pretty_midi

    midi = (folder / item["midi"]).resolve()
    if source_id(midi) != item["midi_sha256"]:
        raise ValueError("External model MIDI fingerprint changed")
    filename = bundle / Path(item["midi"]).name
    if filename.exists():
        raise ValueError("External model MIDI names must be unique in this track")
    shutil.copyfile(midi, filename)
    offset = item["start"]
    notes = [{"start": round(float(n.start) + offset, 5), "end": round(float(n.end) + offset, 5),
              "midi": int(n.pitch), "program": int(instrument.program)}
             for instrument in pretty_midi.PrettyMIDI(str(midi)).instruments if not instrument.is_drum
             for n in instrument.notes]
    return dict(item, file=filename.name, notes=sorted(notes, key=lambda n: n["start"]))


def build_page(title, tracks, bundle, spec=None):
    def listen(clip):
        data = base64.b64encode((bundle / clip).read_bytes()).decode("ascii")
        return f'<audio controls preload="none" src="data:audio/mpeg;base64,{data}"></audio>'

    def label_sequence(rows):
        labels = [row["label"] for row in rows]
        return " → ".join(label for i, label in enumerate(labels) if not i or label != labels[i - 1]) or "无覆盖"

    track_html = []
    status_text = {"apply": "已投影到复核稿", "unresolved": "待定", "keep": "保留"}
    for track in tracks:
        name = track["slug"]
        cards = []
        automatic = track.get("automatic")
        adopted = sum(c["end"] - c["start"] for c in track["cases"] if c["status"] == "apply")
        tally = (f"<p>{automatic['windows_checked']} 个时间窗 · "
                 f"{automatic['windows_with_candidates']} 个窗口有自动候选 · {adopted:.2f} 秒写入试听稿</p>"
                 if automatic else "")
        for case in track["cases"]:
            a, b = case["start"], case["end"]
            original = label_sequence(case["before"])
            revised = label_sequence(case["after"])
            links = []
            for item in case.get("repeats", []):
                left, right = item["seconds"]
                links.append(f'<p>对应录音 {left:.2f}–{right:.2f} s · 移调 {item["transpose_semitones"]:+d} 半音'
                             f' · {escape(label_sequence(item["evidence"]["chord_estimates"]))}</p>'
                             + listen(item["clip"]))
            observations = "".join(f'<li>{escape(item)}</li>' for item in case["findings"])
            candidates = " / ".join(case.get("candidates", []))
            reference_links = " ".join(f'<a href="{name}/{escape(item["file"], quote=True)}">'
                                       f'{escape(item["model"])} MIDI</a>'
                                       for item in case.get("external", []))
            editor = ""
            if spec is not None and case.get("label"):
                states = [("apply", "采用候选"), ("keep", "恢复原识别"), ("unresolved", "待定")]
                options = "".join(f'<option value="{value}"'
                                  f'{" selected" if case["status"] == value else ""}>{label}</option>'
                                  for value, label in states)
                editor = (f'<label class="editor">下一版 <select data-track="{name}" '
                          f'data-case="{escape(case["id"], quote=True)}">{options}</select></label>')
            cards.append(f'''
<article><header><div><small>{a:.2f}–{b:.2f} 秒</small><h3>{escape(case["title"])}</h3></div>
<span class="{case["status"]}">{status_text[case["status"]]}</span></header>
<div class="compare"><div><a href="{name}/before/{name}.player.html?t={a:.3f}"><small>原识别</small></a>
<strong>{escape(original)}</strong></div>
<div><a href="{name}/reviewed/{name}.player.html?t={a:.3f}"><small>复核稿</small></a>
<strong>{escape(revised)}</strong></div></div>
<p>{escape(case["judgment"])}</p>
{editor}
<small>原曲片段 · 从 {case["clip_start"]:.2f} 秒开始，含前后文</small>
{listen(case["clip"])}
{"".join(links)}
<details><summary>候选和取证</summary><p>{escape(candidates)}</p><ul>{observations}</ul>
<a href="{case["packet"]}">结构化证据</a> {reference_links}</details></article>''')
        exports = []
        for version, label in (("before", "原识别"), ("reviewed", "复核稿")):
            p = f"{name}/{version}/{name}"
            exports.append(f'<div><strong>{label}</strong> '
                           f'<a href="{p}.score.sheet.html">跟谱试听</a> '
                           f'<a href="{p}.player.html">和弦时间轴</a> '
                           f'<a href="{p}.score.musicxml">MusicXML</a> '
                           f'<a href="{p}.analysis.md">分析报告</a></div>')
        track_html.append(f'<section id="{name}"><h2>{escape(track["title"])}</h2>{tally}'
                          f'<div class="exports">{"".join(exports)}</div>'
                          f'<div class="cards">{"".join(cards)}</div></section>')
    controls = behavior = ""
    evaluation = ""
    if spec is not None:
        benchmark = spec.get("benchmark")
        if benchmark:
            summary = benchmark["total"]
            length = summary["annotated_seconds"]
            before, after = (summary[k] / length for k in ("correct_before_seconds", "correct_after_seconds"))
            evaluation = (f'<p>合成对照 {length:g} 秒 · 和弦标签 {before:.1%} → {after:.1%} · '
                          f'改对 {summary["fixed_seconds"]:g} 秒 · '
                          f'改错 {summary["broken_seconds"]:g} 秒 · '
                          '<a href="evaluation.json">查看逐段结果</a></p>')
        encoded = json.dumps(spec, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
        controls = """
<p><button id="download">下载修改清单</button> <button id="publish" hidden>发布新版</button>
 <output id="status" aria-live="polite"></output></p>"""
        behavior = f"""
<script type="application/json" id="manifest">{encoded}</script>
<script>
const manifest = JSON.parse(document.getElementById("manifest").textContent);
const status = document.getElementById("status");
const edits = new Map();
for (const field of document.querySelectorAll("select[data-case]")) {{
  const track = manifest.tracks.find(t => t.slug === field.dataset.track);
  const item = track.cases.find(c => c.id === field.dataset.case);
  const original = item.status;
  field.addEventListener("change", () => {{
    item.status = field.value;
    const key = track.slug + "/" + item.id;
    if (item.status === original) edits.delete(key);
    else edits.set(key, item.status);
    status.textContent = edits.size ? `待发布：${{edits.size}} 项` : "";
  }});
}}
document.getElementById("download").addEventListener("click", () => {{
  const draft = {{...manifest, revision: manifest.revision + "-edited"}};
  const object = URL.createObjectURL(new Blob([JSON.stringify(draft, null, 2)], {{type:"application/json"}}));
  const link = document.createElement("a");
  link.href = object; link.download = "harmony-review-edited.json"; link.click();
  setTimeout(() => URL.revokeObjectURL(object), 1000);
  status.textContent = "已下载清单，发布后更新谱面";
}});
const publish = document.getElementById("publish");
if (location.protocol === "http:" && location.hostname === "127.0.0.1") {{
  publish.hidden = false;
  publish.addEventListener("click", async () => {{
    if (!edits.size) {{ status.textContent = "请先选择要修改的判断"; return; }}
    publish.disabled = true;
    status.textContent = "正在重建报告、谱面和播放器…";
    try {{
      const response = await fetch("/publish-review", {{
        method: "POST", headers: {{"Content-Type":"application/json"}},
        body: JSON.stringify({{path: location.pathname, edits: Array.from(edits)}})
      }});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error);
      location.assign(result.url);
    }} catch (err) {{
      status.textContent = err.message;
      publish.disabled = false;
    }}
  }});
}}
</script>"""
    return f'''<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title><style>
:root{{
  color-scheme:light;
  --bg:#f6f4ef;--surface:#ffffff;--surface-2:#f0ede6;
  --ink:#18181b;--muted:#52525b;--line:#e4e0d8;--line-strong:#cfc9bc;
  --accent:#0f5c52;--accent-hover:#0b4840;--accent-soft:#e3f1ee;
  --font-sans:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Hiragino Sans GB","Noto Sans SC","Segoe UI",sans-serif;
  --font-serif:"Iowan Old Style","New York","Songti SC","Noto Serif SC",Georgia,serif;
  --font-mono:"SF Mono",ui-monospace,"JetBrains Mono",Menlo,Consolas,monospace;
  font:15.5px/1.6 var(--font-sans);color:var(--ink);background:var(--bg);
}}
*{{box-sizing:border-box}}
body{{margin:0;-webkit-font-smoothing:antialiased}}
main{{max-width:1140px;margin:auto;padding:38px clamp(18px,3.5vw,32px) 68px}}
h1{{font-family:var(--font-serif);font-size:clamp(28px,4.5vw,42px);letter-spacing:-.025em;margin:0 0 8px;line-height:1.18}}
h2{{font-family:var(--font-serif);font-size:1.45rem;margin:40px 0 12px;padding-bottom:8px;border-bottom:1px solid var(--line)}}
h3{{margin:0;font-size:1.05rem;font-weight:650}}
p{{margin:.6em 0;color:var(--muted)}}
small{{color:var(--muted);font-family:var(--font-mono);font-size:.82rem}}
a{{color:var(--accent);text-underline-offset:3px;font-weight:550}}
a:hover{{color:var(--accent-hover)}}
nav{{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0 24px}}
nav a{{text-decoration:none;padding:6px 12px;border-radius:8px;background:var(--surface);border:1px solid var(--line);font-size:.88rem;box-shadow:0 1px 2px rgba(24,24,27,.04)}}
nav a:hover{{background:var(--accent-soft);border-color:#96c9bf}}
.exports{{display:flex;flex-wrap:wrap;gap:8px 14px;padding:12px 16px;margin-bottom:16px;background:var(--surface-2);border:1px solid var(--line);border-radius:12px;font-size:.9rem}}
.exports a{{text-decoration:none;padding:3px 9px;border-radius:6px;background:var(--surface);border:1px solid var(--line)}}
.exports a:hover{{background:var(--accent-soft)}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,310px),1fr));gap:16px}}
article{{background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:18px 20px;box-shadow:0 2px 8px rgba(24,24,27,.05)}}
header,.compare{{display:flex;justify-content:space-between;align-items:flex-start;gap:10px}}
header span{{font-size:.76rem;font-weight:650;border-radius:999px;padding:3px 10px;white-space:nowrap;background:var(--surface-2);color:var(--muted);border:1px solid var(--line)}}
header .apply{{background:#dcfce7;color:#155e3b;border-color:#a7f3d0}}
header .unresolved{{background:#fef3c7;color:#92400e;border-color:#fde68a}}
.compare{{margin-top:14px}}
.compare div{{min-width:0;flex:1;background:var(--surface-2);border:1px solid var(--line);border-radius:10px;padding:10px 12px}}
.compare strong{{display:block;font-family:var(--font-mono);font-size:.95rem;overflow-wrap:anywhere;color:var(--ink)}}
audio{{width:100%;display:block;height:38px;margin:8px 0 10px}}
details{{margin-top:12px;border-top:1px solid var(--line);padding-top:10px}}
summary{{cursor:pointer;font-weight:550;font-size:.9rem;color:var(--accent)}}
.editor{{display:block;margin:10px 0}}
select,button{{font:550 13.5px/1.2 var(--font-sans);padding:6px 12px;border-radius:8px;border:1px solid var(--line-strong);background:var(--surface);color:var(--ink);cursor:pointer}}
button:hover{{background:var(--surface-2)}}
@media(prefers-color-scheme:dark){{
  :root{{color-scheme:dark;--bg:#131615;--surface:#1c2120;--surface-2:#252c2a;--ink:#ecece8;--muted:#a8b3ae;--line:#2f3835;--line-strong:#3f4a46;--accent:#5ec4b2;--accent-hover:#7dd4c4;--accent-soft:#1d3530}}
  header .apply{{background:#143a2b;color:#86efac;border-color:#1f5741}}
  header .unresolved{{background:#422c10;color:#fcd34d;border-color:#694518}}
}}
</style><main><h1>{escape(title)}</h1><p>对照初判、原音与复核结论。复核稿用于试听比较，含 AI 拟议的和弦修订。</p>
<nav>{"".join(f'<a href="#{t["slug"]}">{escape(t["title"])}</a>' for t in tracks)}
<a href="review.json">修订记录</a></nav>{evaluation}{controls}{"".join(track_html)}{behavior}</main></html>'''


def publish(manifest, output):
    spec = read(manifest)
    if spec["schema"] != "harmony-review-v1" or not spec.get("tracks"):
        raise ValueError("Expected a harmony-review-v1 manifest with tracks")
    if output.exists():
        raise ValueError("Choose a new output directory for this revision")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        bundle = Path(temp) / "bundle"
        bundle.mkdir()
        (bundle / "clips").mkdir()
        tracks = []
        for track in spec["tracks"]:
            slug = track["slug"]
            if not slug.isascii() or not slug.replace("-", "").isalnum() or (bundle / slug).exists():
                raise ValueError("Expected a unique, simple track slug")
            source = (manifest.parent / track["chords"]).resolve()
            data = read(source)
            song = data["song"]
            digest = source_id(source)
            if digest != track["baseline_sha256"]:
                raise ValueError(f"Baseline changed for {slug}")
            audio = Path(song["source_file"]).resolve()
            if source_id(audio) != song["source_sha256"]:
                raise ValueError(f"Recording changed for {slug}")
            grid_path = source.with_name(source.name.replace(".chords.json", ".struct.json"))
            grid = read(grid_path)
            if grid.get("source_sha256") != song["source_sha256"]:
                raise ValueError(f"Beat grid belongs to another recording: {slug}")
            revision = {"id": spec["revision"], "parent_sha256": digest, "source_sha256": song["source_sha256"]}
            draft = project(data, track["cases"], grid.get("beats", []), grid.get("downbeats", []), revision)
            render(bundle / slug / "before", source, slug, data, grid_path, audio)
            render(bundle / slug / "reviewed", source, slug, draft, grid_path, audio)
            references = []
            for item in track.get("external_references", []):
                if (item["source_sha256"] != song["source_sha256"] or
                        not 0 <= item["start"] < item["end"] <= song["duration_sec"]):
                    raise ValueError(f"External model reference time or source mismatch: {slug}")
                references.append(copy_reference(bundle / slug, manifest.parent, item))
            cards = []
            for i, case in enumerate(track["cases"], 1):
                a, b = case["start"], case["end"]
                packet = inspect(source, a, b)
                for window in case.get("probes", []):
                    left, right = window["seconds"]
                    packet.setdefault("original_mix_probes", []).append(
                        probe(audio, song["source_sha256"], left, right, window["pitches"]))
                if case.get("align_repeats"):
                    packet["repeat_alignment"] = compare_occurrences(source, packet, audio)
                if references:
                    windows = [[a, b], *(w["seconds"] for w in case.get("probes", []))]
                    windows.extend(item["seconds"] for item in
                                   packet.get("repeat_alignment", {}).get("occurrences", [])
                                   if item["status"] == "matched")
                    packet["external_note_estimates"] = [
                        dict(item, notes=[n for n in item["notes"]
                                          if any(n["start"] < right and left < n["end"]
                                                 for left, right in windows)])
                        for item in references if any(item["start"] < right and left < item["end"]
                                                      for left, right in windows)
                    ]
                prefix = f"clips/{slug}-{i}"
                clip = prefix + ".mp3"
                clip_start = max(0, a - 1.2)
                excerpt(audio, clip_start, min(song["duration_sec"], b + 1.2), bundle / clip)
                repeats = []
                for j, item in enumerate(packet.get("repeat_alignment", {}).get("occurrences", [])):
                    if item["status"] == "matched":
                        left, right = item["seconds"]
                        peer = f"{prefix}-repeat-{j + 1}.mp3"
                        excerpt(audio, left, right, bundle / peer)
                        repeats.append(dict(item, clip=peer))
                evidence_path = f"{slug}/evidence-{i}.json"
                after = [row for row in draft["chords"] if row["start"] < b and row["end"] > a]
                write(bundle / evidence_path, {"revision": revision, "decision": case, "evidence": packet})
                cards.append(dict(case, before=packet["chord_estimates"], after=after,
                                  packet=evidence_path, clip=clip, clip_start=clip_start, repeats=repeats))
                cards[-1]["external"] = [{k: item[k] for k in ("model", "file")}
                                         for item in packet.get("external_note_estimates", [])]
            tracks.append(dict(track, title=song["title"], cases=cards, revision=revision))
        write(bundle / "review.json", dict(spec, tracks=tracks))
        # Make the exported editable manifest relocatable to Downloads.
        editable = dict(spec, tracks=[
            dict(track, chords=str((manifest.parent / track["chords"]).resolve()),
                 external_references=[dict(item, midi=str((manifest.parent / item["midi"]).resolve()))
                                      for item in track.get("external_references", [])])
            for track in spec["tracks"]])
        write(bundle / "review-manifest.json", editable)
        if spec.get("benchmark"):
            write(bundle / "evaluation.json", spec["benchmark"])
        (bundle / "index.html").write_text(build_page(spec["title"], tracks, bundle, editable), encoding="utf-8")
        os.rename(bundle, output)


def make_automatic_manifest(sources, revision):
    from review_auto import analyze

    tracks = []
    for number, source in enumerate(sources, 1):
        cases, totals = analyze(source)
        for case in cases:
            case["align_repeats"] = case["status"] == "unresolved"
        tracks.append({"slug": f"track-{number}", "chords": str(source.resolve()),
                       "baseline_sha256": source_id(source), "automatic": totals, "cases": cases})
    return {"schema": "harmony-review-v1", "revision": revision, "title": "整曲和声复核", "tracks": tracks}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--auto", action="store_true", help="Use a .chords.json input and analyze the recording")
    args = parser.parse_args()
    try:
        if args.auto:
            with TemporaryDirectory() as temp:
                manifest = Path(temp) / "automatic.json"
                write(manifest, make_automatic_manifest([args.manifest], args.output.name))
                publish(manifest, args.output)
        else:
            publish(args.manifest, args.output)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")
    print(args.output / "index.html")
