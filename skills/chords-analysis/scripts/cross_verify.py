"""Collect time-aligned evidence for an agent reviewing an audio analysis."""
import argparse
import json
import math
from pathlib import Path
import subprocess

from harmony import canonical_quality, label_pitch_classes, parse_label, pc_index, pc_name, QUALITY_INTERVALS
from separation import source_id
from score_evidence import compare_harmony, model_candidates, step_motion, symbolic_candidates, voice_check


def overlapping(rows, start, end):
    return [row for row in rows if row["start"] < end and row["end"] > start]


def context_hypotheses(chords, start, end, pitched_layers):
    """Propose alternatives for an uncertain window and specify what to check."""
    previous = next((row for row in reversed(chords) if row["end"] <= start + .001), None)
    following = next((row for row in chords if row["start"] >= end - .001), None)
    ideas = []
    if previous and previous["label"] != "N" and start - previous["end"] < .75:
        ideas.append({"kind": "continued_harmony", "label": previous["label"],
                      "context_seconds": [previous["start"], previous["end"]],
                      "verify": "Check sustained chord tones, new attacks and changes in bass."})
    if following and following["start"] - end < .75:
        root, quality = parse_label(following["label"])
        if root and canonical_quality(quality) in {"maj", "min", "maj7", "min7"}:
            try:
                tonic = pc_index(root)
            except ValueError:
                return ideas
            guides = {(tonic - 1) % 12, (tonic + 5) % 12}
            notes = {pc_name(int(n["midi"]), use_flats=True)
                     for layer in pitched_layers.values() for n in layer}
            guide_names = sorted(pc_name(pc, use_flats=True) for pc in guides)
            ideas.append({"kind": "dominant_preparation", "resolves_to": following["label"],
                          "resolution_seconds": following["start"], "guide_tones": guide_names,
                          "observed_guide_candidates": sorted(notes.intersection(guide_names)),
                          "alternative_labels": [f"{pc_name(tonic + d, use_flats=True)}:7" for d in (7, 1)],
                          "verify": "Check guide-tone timing and resolution, then distinguish the bass roots."})
    return ideas


def inspect(path, start, end):
    if not path.name.endswith(".chords.json"):
        raise ValueError("Expected a .chords.json file")
    doc = json.loads(path.read_text(encoding="utf-8-sig"))
    song = doc["song"]
    duration = song.get("duration_sec") or max(row["end"] for row in doc["chords"])
    if not 0 <= start < end <= duration:
        raise ValueError(f"Select a recording interval between 0 and {duration} seconds")
    digest = song.get("source_sha256")
    inventory = {}
    prefix = path.name[:-len("chords.json")]

    def sidecar(kind):
        file = path.with_name(prefix + kind + ".json")
        meta = inventory[kind] = {"file": file.name, "status": "missing"}
        if not file.is_file():
            return {}
        data = json.loads(file.read_text(encoding="utf-8-sig"))
        other = data.get("source_sha256") or data.get("song", {}).get("source_sha256")
        if other and digest and other != digest:
            meta["status"] = "different_recording"
            return {}
        meta["status"] = "matching_recording" if digest and other else "unverified_recording"
        return data

    chords = overlapping(doc["chords"], start, end)
    ensemble = doc.get("ensemble", {})
    vote_file = path.name
    if not ensemble.get("intervals"):
        ensemble = sidecar("raw").get("ensemble", {})
        vote_file = inventory["raw"]["file"]
    engines = ensemble.get("engines", [])
    votes = overlapping(ensemble.get("intervals", []), start, end)
    voices = sidecar("voices")
    trans = sidecar("transcription")
    layers = {}
    for role in ("bass", "melody"):
        if role in voices:
            track = voices[role]
            layers["voices." + role] = {
                "input": track.get("source"), "method": track.get("method"),
                "notes": overlapping(track.get("notes", []), start, end)}
    for note in overlapping(trans.get("notes", []), start, end):
        stem = note.get("stem", "mix")
        meta = trans.get("stems", {}).get(stem, {})
        layer = layers.setdefault("transcription." + stem, {
            "input": stem, "separation_model": meta.get("model"),
            "method": meta.get("note_source") or trans.get("engine"), "notes": []})
        if meta.get("note_source") == "voices":
            layer["copied_from"] = "voices." + ("melody" if stem == "vocals" else stem)
        layer["notes"].append({k: note[k] for k in ("start", "end", "midi")})

    # Compare only competing labels for the same interval. A chord change within
    # a longer query should not make adjacent labels into competing hypotheses.
    comparisons = []
    no_chord_claims = []
    pitched_layers = {
        layer: data["notes"] for layer, data in layers.items()
        if data.get("input") != "drums" and data.get("copied_from") not in layers
    }
    for vote in votes:
        labels = sorted({vote[e] for e in engines if vote.get(e)})
        a, b = max(start, vote["start"]), min(end, vote["end"])
        if "N" in labels:
            activity = {}
            for layer, notes in pitched_layers.items():
                hits = overlapping(notes, a, b)
                if hits:
                    activity[layer] = {
                        "overlapping": len(hits),
                        "starting_inside": sum(a <= note["start"] < b for note in hits),
                    }
            no_chord_claims.append({"start": a, "end": b, "engine_labels": labels,
                                    "pitched_note_candidates": activity})
        if len(labels) < 2:
            continue
        tones = {}
        for label in labels:
            root, quality = parse_label(label)
            if root and root != "X" and canonical_quality(quality) in QUALITY_INTERVALS:
                tones[label] = set(label_pitch_classes(label, use_flats=True))
        if len(tones) < 2:
            continue
        common = set.intersection(*tones.values())
        targets = {k: sorted(v - common) for k, v in tones.items()}
        matches = {}
        for layer, notes in pitched_layers.items():
            hits = []
            for note in overlapping(notes, a, b):
                pitch = pc_name(int(note["midi"]), use_flats=True)
                if any(pitch in names for names in targets.values()):
                    hits.append({"pitch": pitch, "midi": note["midi"],
                                 "start": note["start"], "end": note["end"]})
            if hits:
                matches[layer] = hits
        comparisons.append({"start": a, "end": b, "candidate_tones_beyond_common": targets,
                            "matching_note_candidates": matches})

    struct = sidecar("struct")
    materials = sidecar("materials").get("segments", [])
    if materials:
        segments = overlapping(materials, start, end)
        material_ids = {s.get("material") for s in segments} - {None, "-"}
        repeats = [{k: s.get(k) for k in ("start", "end", "material", "label")}
                   for s in materials if s.get("material") in material_ids and s not in segments]
    else:
        struct_segments = [s for s in struct.get("segments", [])
                           if s.get("label") not in (None, "", "start", "end")]
        matched = overlapping(struct_segments, start, end)
        labels = {s.get("label") for s in matched} - {None, ""}
        segments = [{"start": s.get("start"), "end": s.get("end"),
                     "material": s.get("label"), "label": s.get("label")}
                    for s in matched]
        repeats = [{"start": s.get("start"), "end": s.get("end"),
                    "material": s.get("label"), "label": s.get("label")}
                   for s in struct_segments if s.get("label") in labels and s not in matched]
    local = sidecar("localkeys")
    return {"schema": "cross-verification-span-v1", "source_sha256": digest,
            "recording_seconds": [start, end], "primary_file": path.name, "artifacts": inventory,
            "chord_estimates": chords, "engine_votes": {"file": vote_file, "rows": votes},
            "note_estimates": layers, "comparisons": comparisons, "no_chord_claims": no_chord_claims,
            "score_evidence": {
                "symbolic_chord_candidates": symbolic_candidates(trans.get("notes", []), start, end),
                "bachi_candidates": model_candidates(path, digest, start, end, trans),
                "melody_step_motion": step_motion(
                    voices.get("melody", {}).get("notes", []), doc["chords"], start, end),
            },
            "context_hypotheses": context_hypotheses(doc["chords"], start, end, pitched_layers),
            "beats": [t for t in struct.get("beats", []) if start <= t < end],
            "downbeats": [t for t in struct.get("downbeats", []) if start <= t < end],
            "derived_context": {
                "local_key_events": [e for e in local.get("events", []) if start <= e["time"] < end],
                "key_coverage_breaks": overlapping(local.get("breaks", []), start, end),
                "material_segments": [{k: s.get(k) for k in ("start", "end", "material", "label")}
                                      for s in segments],
                "repeat_search_regions": repeats}}


def probe(audio, digest, start, end, pitches):
    import numpy as np

    if digest and source_id(audio) != digest:
        raise ValueError("Audio fingerprint differs from the analyzed recording")
    rate = 22050
    result = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(start), "-i", str(audio),
                             "-t", str(end - start), "-ac", "1", "-ar", str(rate),
                             "-f", "f32le", "-"], check=True, stdout=subprocess.PIPE)
    wave = np.frombuffer(result.stdout, dtype="<f4")
    if len(wave) < 3:
        raise ValueError("Audio window contains too few samples")
    window = np.hanning(len(wave))
    weighted = wave * window
    phase = np.arange(len(wave)) * (2 * np.pi / rate)
    values = {}
    for midi in dict.fromkeys(pitches):
        freq = 440 * 2 ** ((midi - 69) / 12)
        amplitude = abs(weighted @ np.exp(-1j * phase * freq)) * 2 / window.sum()
        values[midi] = round(20 * math.log10(amplitude), 2) if amplitude > 0 else None
    rms = np.sqrt(np.mean(np.square(wave, dtype=np.float64)))
    return {"file": audio.name, "source_verified": bool(digest), "start": start,
            "samples": len(wave), "sample_rate": rate, "window": "hann", "a4_hz": 440,
            "rms_dbfs": round(20 * math.log10(rms), 2) if rms > 0 else None,
            "all_samples_zero": not bool(np.any(wave)),
            "target_frequency_dbfs_by_midi": values}


def compare_occurrences(path, packet, audio):
    """Add candidate alignments and evidence from corresponding original time spans."""
    context = packet["derived_context"]
    start, end = packet["recording_seconds"]
    reference = next((row for row in context["material_segments"]
                      if row["start"] <= start < end <= row["end"]), None)
    if not reference:
        return {"status": "query_outside_one_material_segment", "occurrences": []}
    candidates = [row for row in context["repeat_search_regions"]
                  if row["material"] == reference["material"]]
    if not candidates:
        return {"status": "no_repeat_regions", "occurrences": []}
    grid = packet["artifacts"]["struct"]
    if grid["status"] != "matching_recording":
        return {"status": "beat_grid_unverified", "occurrences": []}
    if audio is None or source_id(audio) != packet["source_sha256"]:
        raise ValueError("Repeat alignment requires the fingerprint-matched original audio")
    from repeat_alignment import align_occurrences

    beats = json.loads(path.with_name(grid["file"]).read_text(encoding="utf-8-sig")).get("beats", [])
    result = align_occurrences(audio, beats, start, end, reference, candidates)
    for item in result["occurrences"]:
        if item["status"] == "matched":
            evidence = inspect(path, *item["seconds"])
            item["evidence"] = {k: evidence[k] for k in
                                ("chord_estimates", "engine_votes", "note_estimates", "downbeats", "score_evidence")}
            item["harmony_comparison"] = compare_harmony(
                packet["chord_estimates"], evidence["chord_estimates"], item["transpose_semitones"])
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("chords", type=Path)
    parser.add_argument("start", type=float)
    parser.add_argument("end", type=float)
    parser.add_argument("--pitches", nargs="+", type=int, metavar="MIDI",
                        help="Measure these MIDI frequencies on the original mix over this window")
    parser.add_argument("--align-repeats", action="store_true",
                        help="Compare this span to other occurrences using the original audio")
    parser.add_argument("--voice-check", action="store_true",
                        help="Measure vocal pitches missing from concurrent transcription events")
    parser.add_argument("--audio", type=Path, help="Override the original recording path")
    args = parser.parse_args()
    try:
        packet = inspect(args.chords, args.start, args.end)
        audio = args.audio
        if args.pitches or args.align_repeats:
            song = json.loads(args.chords.read_text(encoding="utf-8-sig"))["song"]
            if audio is None and song.get("source_file"):
                audio = Path(song["source_file"])
        elif audio is not None:
            raise ValueError("--audio requires --pitches or --align-repeats")
        if args.pitches:
            if any(p < 0 or p > 127 for p in args.pitches):
                raise ValueError("MIDI pitches must be between 0 and 127")
            if audio is None:
                raise ValueError("Supply --audio for this recording")
            packet["original_mix_probe"] = probe(audio, packet["source_sha256"],
                                                 args.start, args.end, args.pitches)
        if args.align_repeats:
            packet["repeat_alignment"] = compare_occurrences(args.chords, packet, audio)
        if args.voice_check:
            from score_evidence import transcription_for

            transcription = transcription_for(args.chords, packet["source_sha256"])
            packet["score_evidence"]["vocal_residual"] = (
                voice_check(args.chords, transcription, (args.start, args.end)) if transcription
                else {"status": "transcription_unavailable", "rows": []})
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(packet, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
