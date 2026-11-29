#!/usr/bin/env python3
"""Step 1e: Basic Pitch 转写原音，或按明确选择转写模型分轨候选。

默认直接转写原音。Demucs 的类别是模型候选，不能用来确认配器。

用法:
  python 01e_transcribe.py <audio> [--outdir out] [--profile mix|standard|detailed]
                            [--stems vocals,bass,other,guitar,piano,mix]
                            [--onset-threshold 0.5] [--frame-threshold 0.3] [--min-note-ms 60]

依赖: basic-pitch(缺失时整个步骤跳过,不影响其它层)
     低音轨优先复用 01c 写出的 <name>.voices.json(其中的 bass 音符由
     basic-pitch + 音域折返 + 单声部化得到,见 bass.py),避免二次推理,
     并保证 MIDI 与转位分析用的是同一份音符。
输出: out/<name>.midi(合并 MIDI)、out/<name>.transcription.json(音符事件)
"""
import argparse, json, math, sys
from collections import defaultdict
from pathlib import Path

from separation import cached_separation, separate_stems, source_id

AUDIO_EXT = {".mp3", ".wav", ".flac", ".m4a", ".ogg", ".aiff", ".aif", ".wma"}
PROGRAMS = {"vocals": 53, "bass": 33, "other": 4, "guitar": 27, "piano": 0, "mix": 4}


def find_audio(path: Path):
    if path.is_file():
        return [path]
    return sorted(p for p in path.rglob("*") if p.suffix.lower() in AUDIO_EXT)


def filter_events(events, duration=None, monophonic=False):
    """Keep recorded onsets. Trim earlier overlaps and preserve same-pitch retriggers."""
    lanes = defaultdict(list)
    for note in sorted(events, key=lambda n: (n["start"], -n["velocity"])):
        event = dict(note)
        if event["start"] < 0:
            event["start"] = 0.0
            event.pop("pitch_bends", None)
        if duration is not None and event["end"] > duration:
            event["end"] = duration
            event.pop("pitch_bends", None)
        if event["end"] <= event["start"]:
            continue
        lane = lanes[None if monophonic else event["midi"]]
        if lane and event["start"] < lane[-1]["end"]:
            prev = lane[-1]
            if event["start"] - prev["start"] < 0.02:
                if event["velocity"] <= prev["velocity"]:
                    continue
                lane.pop()
            else:
                prev["end"] = event["start"]
                prev.pop("pitch_bends", None)
        lane.append(event)
    return sorted((n for lane in lanes.values() for n in lane), key=lambda n: n["start"])


def transcribe(path: Path, onset_thr=0.5, frame_thr=0.3, min_note_ms=60):
    from basic_pitch.inference import predict
    from bass import basic_pitch_model

    _, _, note_events = predict(
        str(path), basic_pitch_model(), onset_threshold=onset_thr,
        frame_threshold=frame_thr, minimum_note_length=min_note_ms)
    notes = []
    for start, end, pitch, amplitude, bends in note_events:
        if not all(math.isfinite(x) for x in (start, end, pitch, amplitude)):
            continue
        if max(0, start) < end and 0 <= pitch <= 127:
            event = {"start": float(start), "end": float(end), "midi": int(pitch),
                     "velocity": min(1.0, max(1 / 127, float(amplitude)))}
            if bends is not None and len(bends):
                event["pitch_bends"] = [int(b) for b in bends]
            notes.append(event)
    return notes


def midi_from_notes(notes, name):
    from basic_pitch.note_creation import note_events_to_midi

    midi = note_events_to_midi([(n["start"], n["end"], n["midi"], n["velocity"],
                                n.get("pitch_bends")) for n in notes])
    for instrument in midi.instruments:
        instrument.name = name
        instrument.program = PROGRAMS[name]
    return midi


def voices_bass_notes(outdir: Path, audio: Path, digest, stem):
    """读取 01c 的 voices.json 里的低音音符(不存在则返回 [])。"""
    p = outdir / f"{audio.stem}.voices.json"
    if not p.exists():
        return []
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    if doc.get("source_sha256") != digest or doc.get("stem_take") != stem.parent.name:
        return []
    return ((doc.get("bass") or {}).get("notes") or [])


def process(audio: Path, outdir: Path, stems_wanted, onset_thr, frame_thr, min_note_ms,
            profile="mix"):
    try:
        import basic_pitch  # noqa: F401
    except Exception as e:
        print(f"[{audio.name}] basic-pitch unavailable ({type(e).__name__}); "
              f"skipping transcription layer", file=sys.stderr)
        return False

    import pretty_midi

    digest = source_id(audio)
    use_stems = (profile != "mix" or bool(stems_wanted)) and stems_wanted != ["mix"]
    base = cached_separation(audio, outdir, digest=digest) if use_stems else None
    stems = {"mix": audio}
    manifests, models = {}, {}
    duration = None
    errors = []
    if base:
        info, stems, manifest = base
        duration = info["frames"] / info["sample_rate"]
        manifests["htdemucs"] = manifest.relative_to(outdir).as_posix()
        models.update({s: "htdemucs" for s in stems})
    if use_stems and profile == "detailed":
        try:
            info, details, manifest = separate_stems(audio, outdir, "htdemucs_6s")
            if info["source_sha256"] != digest or (base and info["frames"] != base[0]["frames"]):
                raise ValueError("Six-source separation does not match the source timeline")
            duration = info["frames"] / info["sample_rate"]
            manifests["htdemucs_6s"] = manifest.relative_to(outdir).as_posix()
            if base:
                for name in ("other", "guitar", "piano"):
                    stems[name] = details[name]
                    models[name] = "htdemucs_6s"
            else:
                stems = details
                models = {s: "htdemucs_6s" for s in stems}
        except Exception as e:
            errors.append(f"Six-source separation failed: {type(e).__name__}: {e}")
            print(f"[{audio.name}] {errors[-1]}", file=sys.stderr)
    wanted = stems_wanted or [s for s in PROGRAMS if s in stems]
    if not use_stems or (list(stems) == ["mix"] and not stems_wanted):
        wanted = ["mix"]
        if use_stems:
            print(f"[{audio.name}] no aligned stems, transcribing the original audio", file=sys.stderr)
    if "mix" in wanted:
        stems["mix"] = audio
    all_notes, candidates = [], []
    merged_midi = pretty_midi.PrettyMIDI()
    per_stem = {}
    outdir.mkdir(parents=True, exist_ok=True)

    for stem in wanted:
        try:
            reuse_bass = (voices_bass_notes(outdir, audio, digest, stems[stem])
                          if stem == "bass" and (onset_thr, frame_thr, min_note_ms) == (0.5, 0.3, 60)
                          else [])
            if reuse_bass:
                print(f"[{audio.name}] bass: reusing voices.json "
                      f"({len(reuse_bass)} notes) ...", flush=True)
                notes = [{"start": float(n["start"]), "end": float(n["end"]),
                          "midi": int(n["midi"]),
                          "velocity": round(float(n.get("amp") or 0.8), 3)}
                         for n in reuse_bass]
                events = notes
            else:
                print(f"[{audio.name}] transcribing {stem} ...", flush=True)
                events = transcribe(stems[stem], onset_thr, frame_thr, min_note_ms)
                candidates.extend(dict(n, stem=stem) for n in events)
            notes = filter_events(events, duration, monophonic=stem in ("vocals", "bass"))
            per_stem[stem] = {"notes": len(notes), "raw_notes": len(events),
                              "model": models.get(stem),
                              "note_source": "voices" if reuse_bass else "basic-pitch"}
            if notes:
                midi = midi_from_notes(notes, stem)
                if wanted != ["mix"]:
                    midi_dest = outdir / f"{audio.stem}.{stem}.midi"
                    midi.write(str(midi_dest))
                    per_stem[stem]["midi"] = midi_dest.name
                merged_midi.instruments.extend(midi.instruments)
            all_notes.extend(dict(n, stem=stem) for n in notes)
        except Exception as e:
            print(f"[{audio.name}] {stem} failed: {type(e).__name__}: {e}", file=sys.stderr)
            per_stem[stem] = {"error": f"{type(e).__name__}: {e}"}

    midi_dest = outdir / f"{audio.stem}.midi"
    midi_path = None
    if merged_midi.instruments:
        try:
            merged_midi.write(str(midi_dest))
            midi_path = midi_dest.name
            if wanted == ["mix"]:
                per_stem["mix"]["midi"] = midi_path
        except Exception as e:
            print(f"  midi write failed: {e}", file=sys.stderr)
            errors.append(f"Could not write merged MIDI: {e}")

    doc = {
        "schema": "transcription-v1",
        "engine": "basic-pitch",
        "profile": profile,
        "status": "mix-only-draft" if wanted == ["mix"] else "review-draft",
        "source_sha256": digest,
        "separations": manifests,
        "errors": errors,
        "stems": per_stem,
        "notes": sorted(all_notes, key=lambda n: n["start"]),
        "candidates": sorted(candidates, key=lambda n: n["start"]),
        "midi": midi_path,
    }
    dest = outdir / f"{audio.stem}.transcription.json"
    dest.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{audio.name}] transcription: {len(all_notes)} notes "
          f"({', '.join(k + '=' + str(v.get('notes', 'x')) for k, v in per_stem.items())})"
          f" -> {dest}", flush=True)
    return bool(all_notes) and not errors and not any("error" in s for s in per_stem.values())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("--outdir", default="out")
    ap.add_argument("--stems", help="逗号分隔，可选 vocals,bass,other,guitar,piano,mix")
    ap.add_argument("--profile", choices=["mix", "standard", "detailed"], default="mix",
                    help="mix 转写原音 (默认)；standard 复用四源候选；detailed 启用六源候选")
    ap.add_argument("--onset-threshold", type=float, default=0.5)
    ap.add_argument("--frame-threshold", type=float, default=0.3)
    ap.add_argument("--min-note-ms", type=int, default=60)
    args = ap.parse_args()
    src = Path(args.input)
    files = find_audio(src)
    if not files:
        print(f"no audio files under {src}", file=sys.stderr)
        sys.exit(1)
    outdir = Path(args.outdir)
    stems = list(dict.fromkeys(s.strip() for s in (args.stems or "").split(",") if s.strip()))
    if set(stems) - PROGRAMS.keys():
        ap.error("--stems expects pitched tracks: vocals,bass,other,guitar,piano,mix")
    ok = sum(process(f, outdir, stems, args.onset_threshold,
                     args.frame_threshold, args.min_note_ms, args.profile) for f in files)
    print(f"done: {ok}/{len(files)} succeeded")
    sys.exit(0 if ok == len(files) else 2)


if __name__ == "__main__":
    main()
