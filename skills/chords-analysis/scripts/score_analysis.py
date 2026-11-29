#!/usr/bin/env python3
"""Convert notation or MIDI to exact score events and per-part statistics."""

import argparse
import hashlib
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, deque
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory

SCORE_EXTENSIONS = {".musicxml", ".xml", ".mxl", ".mid", ".midi", ".mscz", ".mscx", ".json"}
PRINTED_SCORE_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}
BAND_PARTS = {"lead": "Lead guitar", "rhythm": "Rhythm guitar", "bass": "Bass",
              "keys_rh": "Keyboard RH", "keys_lh": "Keyboard LH", "drums": "Drums"}


def beats(value):
    return str(Fraction(str(value)).limit_denominator(1000000))


def lane_summary(events):
    pitches = [pitch for event in events for pitch in event.get("midi", [])]
    attacks = [event for event in events if event["kind"] != "rest" and
               (not event.get("heads") or any(h["tie"] not in ("stop", "continue") for h in event["heads"]))]
    return {"notes": len(pitches), "rests": sum(e["kind"] == "rest" for e in events),
            "unpitched_events": sum(e["kind"] == "unpitched" for e in events),
            "pitch_range": [min(pitches), max(pitches)] if pitches else None,
            "pitch_class_counts": dict(sorted(Counter(p % 12 for p in pitches).items())),
            "onsets_by_measure": dict(Counter(e["measure"] for e in attacks))}


def compact_score(data):
    if data.get("version") != 1 or not data.get("bars") or "tracks" not in data:
        raise ValueError("Expected compact band events v1 with bars and tracks")
    bars, at, meter, tempo = [], Fraction(0), data["time"], data["tempo"]
    for i, spec in enumerate(data["bars"], 1):
        meter = spec.get("time", meter)
        tempo = spec.get("tempo", tempo)
        duration = Fraction(str(spec["length"])) if "length" in spec else Fraction(4 * meter[0], meter[1])
        if duration <= 0 or duration > Fraction(4 * meter[0], meter[1]):
            raise ValueError(f"Invalid duration in bar {i}")
        bars.append(dict(spec, number=i, start_q=beats(at), duration_q=beats(duration),
                         meter=meter, quarter_bpm=tempo, key_fifths=data.get("key", 0)))
        at += duration
    parts = {lane: {"id": lane, "name": name, "events": []} for lane, name in BAND_PARTS.items()}
    for track in data["tracks"]:
        lane, bar = track["part"], track["bar"]
        if not 1 <= bar <= len(bars):
            raise ValueError(f"Unknown bar {bar}")
        for offset, pitch, duration, *extra in track["events"]:
            options = extra[1] if len(extra) > 1 else {}
            pitches = pitch if isinstance(pitch, list) else [] if pitch is None else [pitch]
            dead = options.get("dead", False)
            unpitched = lane == "drums" or dead
            row = {"measure": bar, "offset_q": beats(offset),
                   "start_q": beats(Fraction(bars[bar - 1]["start_q"]) + Fraction(str(offset))),
                   "duration_q": beats(duration),
                   "kind": "rest" if not pitches and not dead else "unpitched" if unpitched else "note",
                   "midi": [] if unpitched else pitches}
            if lane == "drums" and pitches:
                row["drum_midi"] = pitches
            if extra and extra[0] is not None:
                row["tab"] = extra[0]
            if options:
                row["notation"] = options
            parts[lane]["events"].append(row)
    for lane, part in parts.items():
        part["events"].sort(key=lambda n: Fraction(n["start_q"]))
        if lane in data.get("tunings", {}):
            part["tuning"] = data["tunings"][lane]
    return {"title": data["title"], "format": "band-events-v1", "measures": bars,
            "parts": list(parts.values())}


def musicxml_root(path):
    if path.suffix.lower() == ".mxl":
        with zipfile.ZipFile(path) as archive:
            container = ET.fromstring(archive.read("META-INF/container.xml"))
            entry = container.find(".//{*}rootfile")
            if entry is None or not entry.get("full-path"):
                raise ValueError("MXL has no declared MusicXML entry")
            root = ET.fromstring(archive.read(entry.get("full-path")))
    else:
        root = ET.parse(path).getroot()
    for element in root.iter():
        element.tag = element.tag.rsplit("}", 1)[-1]
    return root


def musicxml_playback(path):
    """Recover MusicXML playback tempo and percussion events that music21 can drop."""
    root = musicxml_root(path)
    programs = {}
    for part in root.findall("part-list/score-part"):
        values = {item.get("id"): int(item.findtext("midi-unpitched")) - 1
                  for item in part.findall("midi-instrument") if item.findtext("midi-unpitched")}
        if values:
            programs[part.get("id")] = values
    hits, tempos = {}, {}
    for part in root.findall("part"):
        part_id = part.get("id")
        drum_programs = programs.get(part_id, {})
        divisions = 1
        for measure in part.findall("measure"):
            offset, previous = Fraction(0), Fraction(0)
            number = measure.get("number")
            for item in measure:
                if item.tag == "attributes" and item.findtext("divisions"):
                    divisions = Fraction(item.findtext("divisions"))
                if item.tag in ("direction", "sound"):
                    sound = item.find("sound") if item.tag == "direction" else item
                    bpm = float(sound.get("tempo", 0)) if sound is not None else 0
                    if bpm > 0:
                        shift = sound.find("offset")
                        direction_offset = item.find("offset")
                        if (shift is None and direction_offset is not None
                                and direction_offset.get("sound") == "yes"):
                            shift = direction_offset
                        pos = offset if shift is None else offset + Fraction(shift.text) / divisions
                        tempos.setdefault((part_id, number), {})[pos] = bpm
                    continue
                if item.tag not in ("note", "backup", "forward"):
                    continue
                duration = Fraction(item.findtext("duration", "0")) / divisions
                if item.tag != "note":
                    offset += -duration if item.tag == "backup" else duration
                    continue
                if item.find("chord") is None:
                    previous = offset
                    offset += duration
                instrument = item.find("instrument")
                if drum_programs and item.find("unpitched") is not None and instrument is not None:
                    key = (part_id, number, beats(previous),
                           item.findtext("voice", "1"), item.findtext("staff", "1"),
                           item.find("grace") is not None)
                    hits.setdefault(key, deque()).append(drum_programs.get(instrument.get("id")))
    return hits, tempos


def notation_score(path):
    from music21 import articulations, converter, dynamics, expressions, harmony, key, meter, note, stream, tempo

    is_midi = path.suffix.lower() in (".mid", ".midi")
    score = converter.parse(str(path), forceSource=True, **({"quantizePost": False} if is_midi else {}))
    percussion, xml_tempos = ({}, {}) if is_midi else musicxml_playback(path)
    parts = []
    for i, part in enumerate(list(score.parts) or [score], 1):
        events, bars, markers = [], [], []
        part_instrument = part.getInstrument(returnDefault=False)
        part_id = getattr(part_instrument, "partId", None)
        staff_id = str(part.id).partition("-Staff")[2] or "1"
        playback_tempos = {}
        for measure in part.getElementsByClass(stream.Measure):
            number = measure.measureNumberWithSuffix()
            start = beats(measure.getOffsetInHierarchy(part))
            bars.append({"number": number, "start_q": start,
                         "duration_q": beats(measure.duration.quarterLength)})
            for offset, bpm in xml_tempos.get((part_id, number), {}).items():
                playback_tempos[beats(Fraction(start) + offset)] = bpm
        for item in part.recurse():
            if isinstance(item, meter.TimeSignature):
                value = {"meter": [item.numerator, item.denominator]}
            elif isinstance(item, tempo.MetronomeMark):
                bpm = item.getQuarterBPM()
                if bpm is None or beats(item.getOffsetInHierarchy(part)) in playback_tempos:
                    continue
                value = {"quarter_bpm": float(bpm)}
            elif isinstance(item, key.KeySignature):
                value = {"key_fifths": item.sharps}
                if isinstance(item, key.Key):
                    value.update(tonic=item.tonic.name, mode=item.mode)
            elif isinstance(item, harmony.Harmony):
                value = {"harmony": item.figure}
            elif isinstance(item, dynamics.Dynamic):
                value = {"dynamic": item.value}
            elif isinstance(item, expressions.TextExpression):
                value = {"text": item.content}
            elif isinstance(item, note.GeneralNote):
                measure = item.getContextByClass(stream.Measure)
                voice = item.getContextByClass(stream.Voice)
                start = item.getOffsetInHierarchy(part)
                staff_offset = measure.getOffsetInHierarchy(part) if measure is not None else 0
                measure_no = measure.measureNumberWithSuffix() if measure is not None else None
                voice_id = str(voice.id) if voice is not None else None
                offset = beats(start - staff_offset)
                drum_notes = percussion.get((part_id, measure_no, offset, voice_id or "1",
                                             staff_id, item.duration.isGrace))
                notes = list(getattr(item, "notes", (item,))) if not item.isRest else []
                heads = []
                transposition = None
                if notes and not is_midi and part.atSoundingPitch is False:
                    instrument = item.getInstrument(returnDefault=False) or part_instrument
                    transposition = getattr(instrument, "transposition", None)
                for head in notes:
                    pitch = getattr(head, "pitch", None)
                    sounding = pitch.transpose(transposition) if pitch is not None and transposition else pitch
                    instrument = getattr(head, "storedInstrument", None)
                    position = {}
                    for tech in head.articulations:
                        if isinstance(tech, articulations.StringIndication):
                            position["string"] = tech.number
                        if isinstance(tech, articulations.FretIndication):
                            position["fret"] = tech.number
                    heads.append({"midi": sounding.midi if sounding else None,
                                  "pitch_space": sounding.ps if sounding else None,
                                  "written_midi": pitch.midi if pitch else None,
                                  "spelling": pitch.nameWithOctave if pitch else None,
                                  "drum_midi": (drum_notes.popleft() if pitch is None and drum_notes else
                                                getattr(instrument, "midiUnpitched", None)),
                                  "tie": head.tie.type if head.tie else None,
                                  "velocity": head.volume.velocity,
                                  "notehead": getattr(head, "notehead", None), "tab": position or None})
                pitches = [h["midi"] for h in heads if h["midi"] is not None]
                events.append({"measure": measure_no, "voice": voice_id,
                               "start_q": beats(start), "offset_q": offset,
                               "duration_q": beats(item.duration.quarterLength),
                               "grace": item.duration.isGrace,
                               "articulations": [type(a).__name__ for a in item.articulations],
                               "expressions": [type(e).__name__ for e in item.expressions],
                               "tuplets": [[t.numberNotesActual, t.numberNotesNormal]
                                           for t in item.duration.tuplets],
                               "kind": "rest" if item.isRest else "note" if pitches else "unpitched",
                               "midi": pitches, "heads": heads})
                continue
            else:
                continue
            markers.append(dict(value, start_q=beats(item.getOffsetInHierarchy(part))))
        markers.extend({"start_q": offset, "quarter_bpm": bpm} for offset, bpm in playback_tempos.items())
        markers.sort(key=lambda marker: Fraction(marker["start_q"]))
        parts.append({"id": f"part-{i}", "name": getattr(part, "partName", None) or f"Part {i}",
                      "measures": bars, "markers": markers, "events": events})
    title = score.metadata.title if score.metadata else None
    return {"title": title or path.stem, "format": "midi" if is_midi else "musicxml", "parts": parts}


def analyze(path, musescore=None):
    ext = path.suffix.lower()
    if ext not in SCORE_EXTENSIONS:
        raise ValueError(f"Unsupported score format: {ext}")
    if ext == ".json":
        result = compact_score(json.loads(path.read_text(encoding="utf-8-sig")))
    elif ext in (".mscz", ".mscx"):
        from band_score import musescore_binary

        with TemporaryDirectory() as tmp:
            target = Path(tmp) / (path.stem + ".musicxml")
            subprocess.run([str(musescore_binary(musescore)), "-o", str(target), str(path.resolve())],
                           check=True, timeout=240)
            result = notation_score(target)
        result["format"] = ext[1:]
    else:
        result = notation_score(path)
    for part in result["parts"]:
        part["summary"] = lane_summary(part["events"])
    result["schema"] = "score-analysis-v1"
    result["source"] = {"file": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("score", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--musescore", type=Path)
    args = parser.parse_args()
    if args.score.resolve() == args.output.resolve():
        parser.error("input and output must be different files")
    result = analyze(args.score, args.musescore)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(result['parts'])} parts -> {args.output}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, ET.ParseError, zipfile.BadZipFile) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
