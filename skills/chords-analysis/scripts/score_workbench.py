#!/usr/bin/env python3
"""Review a score against audio and recompute composition observations after edits."""

import argparse
import copy
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from string import Template
from tempfile import TemporaryDirectory
from urllib.parse import quote

from composition import analyze_composition, measures
from i18n import add_language_argument, language_for, translator
from score_alignment import align_score
from score_analysis import PRINTED_SCORE_EXTENSIONS, analyze, lane_summary
from separation import source_id


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def dump_json(path, doc):
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")


def open_score(path, omr_bin=None):
    if path.suffix.lower() not in PRINTED_SCORE_EXTENSIONS:
        if path.suffix.lower() == ".json":
            doc = read_json(path)
            if doc.get("schema") == "score-analysis-v1":
                return doc
        return analyze(path)
    executable = omr_bin or shutil.which("audiveris")
    if not executable:
        raise ValueError("Printed scores need Audiveris. Pass --omr-bin or import its exported MusicXML.")
    with TemporaryDirectory() as tmp:
        subprocess.run([str(executable), "-batch", "-export", "-output", tmp, "--", str(path.resolve())],
                       check=True, timeout=600)
        candidates = [p for p in Path(tmp).rglob("*") if p.suffix.lower() in (".mxl", ".musicxml")]
        if len(candidates) != 1:
            raise ValueError("Audiveris must return one score. Export the selected score from Audiveris and retry.")
        score = analyze(candidates[0])
    score["source"] = {"file": str(path.resolve()), "sha256": source_id(path), "recognizer": "audiveris"}
    return score


def apply_edits(original, patch):
    from music21 import pitch

    if not isinstance(patch, dict) or patch.get("schema") != "score-edits-v1" or not isinstance(patch.get("edits"), list):
        raise ValueError("Expected a score-edits-v1 object")
    if patch.get("source_sha256") != original["source"]["sha256"]:
        raise ValueError("Edits belong to a different score")
    score = copy.deepcopy(original)
    parts = {p["id"]: p for p in score["parts"]}
    seen = set()
    for edit in patch["edits"]:
        part_id, index, midi = edit["part"], edit["event"], edit["midi"]
        if (part_id, index) in seen or type(index) is not int or not 0 <= index < len(parts[part_id]["events"]):
            raise ValueError("Each edit must identify a different existing event")
        seen.add((part_id, index))
        event = parts[part_id]["events"][index]
        if (event["kind"] != "note" or not isinstance(midi, list) or len(midi) != len(event["midi"])
                or any(type(p) is not int or not 0 <= p < 128 for p in midi)):
            raise ValueError("A pitch edit must retain the number of MIDI pitches in the event")
        pitched = [h for h in event.get("heads", []) if h.get("midi") is not None]
        for head, changed in zip(pitched, midi):
            diff = changed - head["midi"]
            if not diff:
                continue
            written = (head["midi"] if head.get("written_midi") is None else head["written_midi"]) + diff
            head.update(midi=changed, pitch_space=changed, written_midi=written,
                        spelling=pitch.Pitch(written).nameWithOctave, tab=None)
        if event["midi"] != midi:
            event.pop("tab", None)
        event["midi"] = midi
    for part in parts.values():
        part["summary"] = lane_summary(part["events"])
    return score


PAGE = Template(r"""<!doctype html><html lang="$lang"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>${title}</title>
<style>
:root{
  color-scheme:light;
  --paper:#f6f4ef;--surface:#ffffff;--surface-2:#f0ede6;
  --ink:#18181b;--muted:#52525b;--line:#e4e0d8;--line-strong:#cfc9bc;
  --accent:#0f5c52;--accent-hover:#0b4840;--accent-soft:#e3f1ee;
  --font-sans:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Hiragino Sans GB","Noto Sans SC","Segoe UI",sans-serif;
  --font-serif:"Iowan Old Style","New York","Songti SC","Noto Serif SC",Georgia,serif;
  --font-mono:"SF Mono",ui-monospace,"JetBrains Mono",Menlo,Consolas,monospace;
}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.6 var(--font-sans);-webkit-font-smoothing:antialiased}
[hidden]{display:none!important}
main{max-width:1120px;margin:auto;padding:28px clamp(16px,3vw,32px) 56px}
h1,h2,h3{line-height:1.25;letter-spacing:-.015em}
h1{font-family:var(--font-serif);font-size:clamp(1.7rem,4vw,2.5rem);margin:0 0 18px;padding-bottom:14px;border-bottom:1px solid var(--line)}
h2{font-family:var(--font-serif);font-size:1.25rem;margin:0 0 6px}
h3{font-size:.82rem;font-weight:700;letter-spacing:.05em;text-transform:uppercase;color:var(--accent);margin:0 0 10px;padding-bottom:6px;border-bottom:1px solid var(--line)}
p{margin:.4rem 0 1rem;color:var(--muted);font-size:.93rem}
.toolbar{
  display:flex;gap:10px 12px;align-items:center;flex-wrap:wrap;
  margin-bottom:14px;padding:12px 16px;background:var(--surface);
  border:1px solid var(--line);border-radius:12px;box-shadow:0 1px 3px rgba(24,24,27,.04);
}
.toolbar label{display:inline-flex;align-items:center;gap:8px;font-weight:600;font-size:.9rem;color:var(--muted)}
audio{width:min(100%,440px);height:38px}
select,button,input{
  font:550 13.5px/1.25 var(--font-sans);color:var(--ink);
  border:1px solid var(--line-strong);border-radius:8px;padding:7px 12px;background:var(--surface);
  box-shadow:0 1px 2px rgba(24,24,27,.04);transition:background .15s,border-color .15s,box-shadow .15s;
}
input{font-family:var(--font-mono);font-size:13px}
input:focus,select:focus{border-color:var(--accent);outline:none;box-shadow:0 0 0 3px rgba(15,92,82,.14)}
button{cursor:pointer}
button:hover{background:var(--surface-2)}
button.primary{background:var(--accent);color:#fff;border-color:var(--accent);font-weight:600;box-shadow:0 1px 3px rgba(15,92,82,.25)}
button.primary:hover{background:var(--accent-hover);border-color:var(--accent-hover)}
#status{font-family:var(--font-mono);font-size:12.5px;color:var(--accent);min-height:1.2em}
.columns{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px;margin:18px 0}
section{
  background:var(--surface);border:1px solid var(--line);border-radius:14px;
  padding:16px 18px;box-shadow:0 1px 3px rgba(24,24,27,.04);
}
ul{padding-left:1.15rem;margin:0}
li{margin:.42rem 0;font-size:.9rem;color:var(--ink)}
table{width:100%;border-collapse:collapse;font-size:.9rem;font-variant-numeric:tabular-nums;margin-bottom:14px}
th,td{text-align:left;border-bottom:1px solid var(--line);padding:8px 10px}
th{background:var(--surface-2);color:var(--muted);font-size:.78rem;font-weight:650;letter-spacing:.03em}
tbody tr:hover{background:#faf9f6}
td input{width:min(13rem,100%);padding:5px 8px}
.notes{overflow:auto}
.notes .toolbar{margin:12px 0 0;padding:0;border:0;box-shadow:none;background:transparent}
small{color:var(--muted)}
</style><main><h1 id="title"></h1>
<div class="toolbar"><label>${measure} <select id="bar"></select></label><button id="prev-bar" type="button" aria-label="Previous measure">‹</button><button id="next-bar" type="button" aria-label="Next measure">›</button><audio controls preload="metadata"></audio><button id="play" class="primary">${loop}</button></div>
<div class="toolbar" id="anchor-tools" hidden><label>${measure_start} <input id="anchor" type="number" min="0" step="0.001"></label><button id="set-anchor">${apply_anchor}</button><button id="save-anchors">${download_anchors}</button></div>
<p id="status" role="status"></p>
<div class="columns" id="findings"></div>
<section class="notes"><h2>${edit_pitch}</h2><p>${pitch_help}</p>
<table><thead><tr><th>${part}</th><th>${offset}</th><th>${duration}</th><th>${pitch}</th></tr></thead><tbody></tbody></table>
<div class="toolbar"><button id="apply" class="primary">${apply_edits}</button><button id="save">${download_edits}</button></div></section></main>
<script id="data" type="application/json">$data</script>
<script>
const data = JSON.parse(document.querySelector('#data').textContent);
const dom = (s) => document.querySelector(s);
const elem = (tag,text) => { const n=document.createElement(tag); if(text!==undefined)n.textContent=text; return n; };
const {labels, messages} = data;
const message = (key, fields = {}) => messages[key].replace(/\{(\w+)\}/g, (_, name) => fields[name]);
const status=dom('#status'), select=dom('#bar'), audio=dom('audio');
const edits=new Map(data.seedEdits.map(e=>[`$${e.part}:$${e.event}`,e]));
let analysis=data.analysis, loop=null;
let anchors=new Map(data.anchors.map(a=>[a.q,a.seconds]));
const selected=()=>data.bars[+select.value];
dom('#title').textContent=data.score.title;
data.bars.forEach((b,i)=>{const n=elem('option',message('measure', {number:b.measure}) + (b.occurrence>1 ? message('occurrence', {number:b.occurrence}) : ''));n.value=i;select.append(n);});
const prevBtn=dom('#prev-bar'), nextBtn=dom('#next-bar');
function stepBar(delta){const next=Math.max(0,Math.min(data.bars.length-1,+select.value+delta));if(next!==+select.value){select.value=next;render();}}
prevBtn.onclick=()=>stepBar(-1); nextBtn.onclick=()=>stepBar(1);
if(data.audio)audio.src=data.audio; else {audio.hidden=true;dom('#play').hidden=true;}
dom('#anchor-tools').hidden=!data.audio;
dom('#apply').hidden = !data.live;
if(!data.live)status.textContent=messages.offline;
function render(){
  const b=selected(); if(!b)return;
  const anchor=dom('#anchor');anchor.value=anchors.get(b.start_q)??b.start_seconds??'';
  const panels=dom('#findings');panels.replaceChildren();
  for(const [id,name] of [['classical',messages.classical],['jazz',messages.jazz],['modern',messages.modern]]){
    const box=elem('section'), list=elem('ul');box.append(elem('h3',name),list);
    if(id==='classical')for(const w of analysis.harmony_windows.filter(x=>x.measure===b.measure&&x.roman)){
      list.append(elem('li',`$${message('beat', {position:w.start_q})} · $${w.key} $${w.roman}`));
    }
    for(const item of analysis[id].filter(x=>x.measure===b.measure)){
      const parts = [labels[item.kind]||item.kind, item.symbol, item.forte_class, item.voicing==='quartal-stack-candidate'?messages.quartal:null,
        item.collection==='whole-tone'?messages.wholeTone:item.collection==='octatonic-candidate'?messages.octatonic:null,
        item.roots?.join(' → '), item.evidence?.filter(Boolean).join(' → '),item.pitch_classes?.join(', '),
        item.extensions?.join(', '),item.semitone_targets?.map(x=>`$${x.from_pc}→$${x.to_pc}`).join(', ')].filter(Boolean);
      list.append(elem('li',`$${message('beat', {position:item.start_q})} · $${parts.join(' · ')}`));
    }
    if(!list.children.length)list.append(elem('li',messages.empty));
    panels.append(box);
  }
  const summary=elem('section'), texList=elem('ul');summary.append(elem('h3',messages.texture),texList);
  const tex=analysis.texture.find(x=>x.measure===b.measure);
  if(tex){const partNames=Object.fromEntries(data.score.parts.map(p=>[p.id,p.name]));
    const text=Object.entries(tex.attacks_by_part).map(([id,n])=>`$${partNames[id]||id} $${n}`);
    texList.append(elem('li',message('attacks', {count:text.join(' / ')||'0'})));}
  const q = x=>{const [n,d]=x.split('/').map(Number);return n/(d||1)};
  const begin=q(b.score_start_q), end=begin+q(b.end_q)-q(b.start_q);
  const moves=analysis.pairwise_voice_leading.filter(m=>q(m.at_q)>=begin&&q(m.at_q)<end);
  if(moves.length){const count=Object.create(null);for(const m of moves)count[m.kind]=(count[m.kind]||0)+1;
    texList.append(elem('li',Object.entries(count).map(([k,n])=>`$${labels[k]||k} $${n}`).join(' / ')));}
  for(const m of analysis.motives.filter(m=>m.entries.some(e=>q(e.start_q)>=begin&&q(e.start_q)<end)).slice(0,6)){
    texList.append(elem('li',message('motif', {intervals:m.intervals.join(', '), count:m.entries.length})));
  }
  if(!texList.children.length)texList.append(elem('li',messages.empty));
  prevBtn.disabled=+select.value<=0; nextBtn.disabled=+select.value>=data.bars.length-1;
  panels.append(summary);
  const body=dom('tbody');body.replaceChildren();
  for(const p of data.score.parts){p.events.forEach((event,i)=>{
    if(String(event.measure)!==b.measure||event.kind!=='note')return;
    const tr=elem('tr'), td=elem('td'), input=elem('input');
    const id=`$${p.id}:$${i}`;input.value=(edits.get(id)?.midi||event.midi).join(', ');
    input.setAttribute('aria-label',message('pitchLabel', {part:p.name, offset:event.offset_q}));
    input.onchange=()=>{const tokens=input.value.trim().split(/\s*[,，]\s*/),values=tokens.map(Number);
      if(values.length!==event.midi.length||tokens.some(x=>!/^\d+$$/.test(x))||values.some(x=>x>127)){
        input.setCustomValidity(messages.invalidPitches);input.reportValidity();return;}
      input.setCustomValidity('');
      if(values.every((v,i)=>v===event.midi[i]))edits.delete(id);else edits.set(id,{part:p.id,event:i,midi:values});};
    td.append(input);tr.append(elem('td',p.name),elem('td',event.offset_q),elem('td',event.duration_q),td);body.append(tr);
  });}
}
select.onchange=()=>{loop=null;audio.pause();render();};
dom('#play').onclick=()=>{const b=selected(); if(!b||b.start_seconds==null)return;
  loop=b;audio.currentTime=b.start_seconds;audio.play().catch(e=>status.textContent=e.message);};
audio.ontimeupdate=()=>{if(loop&&audio.currentTime>=loop.end_seconds)audio.currentTime=loop.start_seconds;};
audio.onended=()=>{if(loop){audio.currentTime=loop.start_seconds;audio.play().catch(()=>{});}};
const patch=()=>({schema:'score-edits-v1',source_sha256:data.score.source.sha256,edits:[...edits.values()]});
const anchorList=()=>[...anchors].map(([q,seconds])=>({q,seconds}));
function download(value,name){const a=elem('a'),url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}));
  a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),3000);}
async function send(path,body){const reply=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  const result=await reply.json();if(!reply.ok)throw Error(result.error);return result;}
dom('#save').onclick=()=>download(patch(),'score-edits.json');
dom('#save-anchors').onclick=()=>download(anchorList(),'score-anchors.json');
dom('#set-anchor').onclick=async()=>{const b=selected(), input=dom('#anchor');if(!b||!input.reportValidity()||!input.value)return;
  const previous=new Map(anchors);anchors.set(b.start_q,Number(input.value));
  if(!data.live){status.textContent=messages.anchorSaved;return;}
  try{const adjusted=await send('/alignment',{anchors:anchorList(),patch:patch()});data.bars=adjusted.measures;
    anchors=new Map(adjusted.anchors.map(a=>[a.q,a.seconds]));loop=null;audio.pause();render();status.textContent=messages.realigned;
  }catch(e){anchors=previous;status.textContent=e.message;}};
dom('#apply').onclick=async()=>{try{analysis=await send('/analysis',patch());render();status.textContent=messages.recomputed;
  }catch(e){status.textContent=e.message;}};
render();
</script></html>""")


def review_html(score, analysis, alignment, audio_url=None, live=False, seed_edits=None, *, lang=None):
    lang = language_for(lang)
    tr = translator(lang)
    bars = alignment["measures"] if alignment else [
        {"measure": str(b["number"]), "occurrence": 1, "score_start_q": b["start_q"], "start_q": b["start_q"],
         "end_q": str(Fraction(b["start_q"]) + Fraction(b["duration_q"]))} for b in measures(score)]
    data = {"score": score, "analysis": analysis, "bars": bars, "audio": audio_url, "live": live,
            "anchors": alignment["anchors"] if alignment else [], "seedEdits": seed_edits or []}
    static_labels = {
        "title": html.escape(tr("Score Review", "谱面复核")),
        "measure": html.escape(tr("Measure", "小节")),
        "loop": html.escape(tr("Loop measure", "循环试听")),
        "measure_start": html.escape(tr("Measure start (seconds)", "小节起点（秒）")),
        "apply_anchor": html.escape(tr("Apply anchor", "应用锚点")),
        "download_anchors": html.escape(tr("Download anchors JSON", "下载锚点 JSON")),
        "edit_pitch": html.escape(tr("Edit pitches", "修订音高")),
        "pitch_help": html.escape(tr("Enter comma-separated MIDI pitches. Edits are saved separately.", "用逗号分隔 MIDI 音高。修订保留原谱文件。")),
        "part": html.escape(tr("Part", "声部")),
        "offset": html.escape(tr("Beat position", "拍位")),
        "duration": html.escape(tr("Duration", "时值")),
        "pitch": html.escape(tr("Pitch", "音高")),
        "apply_edits": html.escape(tr("Apply and recompute", "应用并重算")),
        "download_edits": html.escape(tr("Download edits JSON", "下载修订 JSON")),
    }
    messages = {
        "offline": tr("Save your edits and use --edits to rerun the analysis.", "保存修订后，可用 --edits 重算分析。"),
        "classical": tr("Classical function", "古典功能"),
        "jazz": tr("Jazz harmony", "爵士和声"),
        "modern": tr("Modern harmony", "现代和声"),
        "quartal": tr("Quartal stack", "四度叠置"),
        "wholeTone": tr("Whole-tone collection", "全音集合"),
        "octatonic": tr("Octatonic candidate", "八声音阶候选"),
        "empty": tr("No observations for this measure", "此小节无匹配的观察项"),
        "texture": tr("Texture and Motives", "织体与动机"),
        "invalidPitches": tr("Enter the same number of integers between 0 and 127.", "输入等量的 0 到 127 整数"),
        "anchorSaved": tr("Anchor recorded. Download the JSON and rerun with --anchors.", "已记录锚点。下载 JSON 后用 --anchors 重算。"),
        "realigned": tr("Recording realigned.", "已重新对齐录音。"),
        "recomputed": tr("Analysis recomputed with the edits.", "已按修订重算。"),
        "measure": tr("Measure {number}", "第 {number} 小节"),
        "occurrence": tr(" · occurrence {number}", " · 第 {number} 次"),
        "beat": tr("Beat position {position}", "第 {position} 拍位"),
        "attacks": tr("Attacks · {count}", "起音数 · {count}"),
        "motif": tr("Intervals {intervals} · {count} occurrences", "音程 {intervals} · 出现 {count} 次"),
        "pitchLabel": tr("{part} MIDI pitch at {offset}", "{part} {offset} 的 MIDI 音高"),
    }
    labels = {
        "authentic-cadence-candidate": tr("Authentic cadence candidate", "正格终止候选"),
        "ii-V-I": tr("ii–V–I", "ii–V–I"),
        "ii-subV-I": tr("ii–♭II⁷–I", "ii–♭II⁷–I"),
        "tritone-substitution-candidate": tr("Tritone substitution candidate", "三全音替代候选"),
        "extended-voicing": tr("Extended or altered voicing", "延伸／变化和弦"),
        "guide-tone-resolution-candidate": tr("Guide-tone resolution candidate", "引导音半音解决候选"),
        "pitch-class-set": tr("Pitch-class set", "音级集合"),
        "parallel-voicings": tr("Parallel voicings", "平行和弦配置"),
        "pedal-candidate": tr("Pedal candidate", "持续低音候选"),
        "contrary-motion": tr("Contrary motion", "反向运动"),
        "oblique-motion": tr("Oblique motion", "斜向运动"),
        "retained-tones": tr("Retained tones", "保持音"),
        "parallel-octaves": tr("Parallel octaves", "平行八度"),
        "parallel-fifths": tr("Parallel fifths", "平行五度"),
    }
    data.update(messages=messages, labels=labels)
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return PAGE.substitute(lang=lang, data=payload, **static_labels)


def serve(score, audio, order, page, port):
    class Review(BaseHTTPRequestHandler):
        def local_host(self):
            return self.headers.get("Host", "").split(":", 1)[0] in {"127.0.0.1", "localhost"}

        def send_content(self, data, mime, code=200):
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if not self.local_host():
                self.send_error(403)
                return
            if self.path == "/":
                self.send_content(page.encode(), "text/html; charset=utf-8")
            elif self.path == "/audio" and audio:
                self.audio_range()
            else:
                self.send_error(404)

        def audio_range(self):
            size = audio.stat().st_size
            request = self.headers.get("Range")
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", request) if request else None
            start = int(match[1]) if match else 0
            end = min(size - 1, int(match[2])) if match and match[2] else size - 1
            if start > end:
                self.send_error(416)
                return
            self.send_response(206 if match else 200)
            self.send_header("Content-Type", mimetypes.guess_type(str(audio))[0] or "application/octet-stream")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if match:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            with audio.open("rb") as src:
                src.seek(start)
                remaining = end - start + 1
                while remaining:
                    block = src.read(min(remaining, 65536))
                    if not block:
                        break
                    self.wfile.write(block)
                    remaining -= len(block)

        def do_POST(self):
            if not self.local_host():
                self.send_error(403)
                return
            if self.path != "/analysis" and not (self.path == "/alignment" and audio):
                self.send_error(404)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_error(415)
                return
            try:
                length = int(self.headers.get("Content-Length", 0))
                if not 0 < length <= 1048576:
                    raise ValueError("Invalid edit size")
                patch = json.loads(self.rfile.read(length))
                if self.path == "/alignment":
                    result = align_score(apply_edits(score, patch["patch"]), audio, order, patch["anchors"])
                else:
                    result = analyze_composition(apply_edits(score, patch))
                self.send_content(json.dumps(result, ensure_ascii=False).encode(), "application/json")
            except (TypeError, ValueError, KeyError) as exc:
                self.send_content(json.dumps({"error": str(exc)}).encode(), "application/json", 400)

    with ThreadingHTTPServer(("127.0.0.1", port), Review) as server:
        print(f"http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("score", type=Path)
    parser.add_argument("--audio", type=Path)
    parser.add_argument("--order", type=Path, help="JSON array of performed measure labels, including repetitions")
    parser.add_argument("--anchors", type=Path, help="JSON list of playback quarter-note positions and seconds")
    parser.add_argument("--edits", type=Path)
    parser.add_argument("--omr-bin", type=Path)
    parser.add_argument("--outdir", type=Path, default=Path("out"))
    parser.add_argument("--serve", action="store_true", help="Serve the editable review on the loopback interface")
    parser.add_argument("--port", type=int, default=8765)
    add_language_argument(parser)
    args = parser.parse_args()
    if (args.order or args.anchors) and not args.audio:
        parser.error("--order and --anchors require --audio")
    try:
        original = open_score(args.score, args.omr_bin)
        patch = read_json(args.edits) if args.edits else None
        score = apply_edits(original, patch) if patch else original
        analysis = analyze_composition(score)
        order = read_json(args.order) if args.order else None
        alignment = align_score(score, args.audio, order,
                                read_json(args.anchors) if args.anchors else None) if args.audio else None
        args.outdir.mkdir(parents=True, exist_ok=True)
        name = args.score.stem.removesuffix(".score-analysis").removesuffix(".score")
        numeric = args.outdir / f"{name}.score-analysis.json"
        if numeric.resolve() != args.score.resolve():
            dump_json(numeric, score)
        dump_json(args.outdir / f"{name}.composition.json", analysis)
        if alignment:
            dump_json(args.outdir / f"{name}.alignment.json", alignment)
        review = args.outdir / f"{name}.score-review.html"
        audio_url = quote(os.path.relpath(args.audio.resolve(), args.outdir.resolve())) if args.audio else None
        seed_edits = patch["edits"] if patch else []
        review.write_text(review_html(original, analysis, alignment, audio_url, seed_edits=seed_edits, lang=args.lang), encoding="utf-8")
        print(review)
        if args.serve:
            live = review_html(original, analysis, alignment, "/audio" if args.audio else None, True, seed_edits, lang=args.lang)
            serve(original, args.audio, order, live, args.port)
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
