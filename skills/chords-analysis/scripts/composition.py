"""Explainable classical, jazz, and modern observations from score events."""

from collections import Counter, defaultdict
from bisect import bisect_left
from fractions import Fraction
from functools import lru_cache
from itertools import combinations
import re

from music21 import chord, harmony, key, pitch, roman


def measures(score):
    grid = score.get("measures") or next((p["measures"] for p in score["parts"] if p.get("measures")), [])
    if grid:
        return grid
    end = max((Fraction(n["start_q"]) + Fraction(n["duration_q"])
               for p in score["parts"] for n in p["events"]), default=Fraction(0))
    return [{"number": i // 4 + 1, "start_q": str(i), "duration_q": str(min(4, end - i))}
            for i in range(0, -(-end.numerator // end.denominator), 4)]


def sounding_notes(score):
    for part in score["parts"]:
        for i, n in enumerate(part["events"]):
            start = Fraction(n["start_q"])
            duration = Fraction(n["duration_q"])
            if n["midi"] and duration > 0:
                tied = [h for h in n.get("heads", []) if h.get("midi") is not None]
                for j, value in enumerate(n["midi"]):
                    continuation = j < len(tied) and tied[j].get("tie") in ("stop", "continue")
                    yield (start, start + duration, value, part["id"], n.get("voice"), i, not continuation)


def pc_name(pc):
    return pitch.Pitch(pc).name


@lru_cache(maxsize=2048)
def chord_symbol(symbol):
    symbol = symbol.replace("♯", "#").replace("♭", "b")
    symbol = re.sub(r"[øØ]7?", "m7b5", symbol)
    symbol = re.sub(r"[Δ∆](?![0-9])", "maj7", symbol)
    symbol = re.sub(r"[Δ∆](?=[0-9])", "maj", symbol)
    symbol = re.sub(r"(^|/)([A-G])b", r"\1\2-", symbol)
    symbol = re.sub(r"maj(?=[0-9])", "M", symbol).replace("(", "").replace(")", "").replace(",", "")
    return harmony.ChordSymbol(symbol)


@lru_cache(maxsize=2048)
def symbol_info(symbol, notes):
    if symbol:
        try:
            cs = chord_symbol(symbol)
            return cs.root().pitchClass, cs.chordKind, cs.bass().pitchClass
        except (ValueError, TypeError, AttributeError):
            pass
    if len({m % 12 for m in notes}) < 3:
        return None, None, None
    c = chord.Chord(notes)
    return c.root().pitchClass, c.quality, min(notes) % 12


def harmony_windows(score, grid, notes):
    symbols = {Fraction(b["start_q"]): b["chord"] for b in grid if b.get("chord")}
    keys = {Fraction(b["start_q"]): key.KeySignature(b["key_fifths"]).asKey()
            for b in grid if "key_fifths" in b}
    for part in reversed(score["parts"]):
        for marker in part.get("markers", []):
            at = Fraction(marker["start_q"])
            if marker.get("harmony"):
                symbols[at] = marker["harmony"]
            if "key_fifths" in marker:
                keys[at] = (key.Key(marker["tonic"], marker["mode"]) if marker.get("tonic") and marker.get("mode")
                            else key.KeySignature(marker["key_fifths"]).asKey())

    starts = defaultdict(list)
    for event in notes:
        starts[event[0]].append(event)
    times_with_evidence = sorted(set(starts) | set(symbols))
    key_times = sorted(keys)
    active, records = [], []
    for bar in grid:
        start = Fraction(bar["start_q"])
        end = start + Fraction(bar["duration_q"])
        times = times_with_evidence[bisect_left(times_with_evidence, start):bisect_left(times_with_evidence, end)]
        if not times or times[0] != start:
            times.insert(0, start)
        for at in times:
            active = [n for n in active if n[1] > at]
            active.extend(starts.get(at, []))
            tones = tuple(sorted({n[2] for n in active}))
            symbol = symbols.get(at)
            if len({m % 12 for m in tones}) < 3 and not symbol:
                continue
            if not symbol and records and records[-1]["measure"] == str(bar["number"]) and tones == tuple(records[-1]["pitches"]):
                continue
            root, quality, symbol_bass = symbol_info(symbol, tones)
            bass = min(tones) % 12 if tones else symbol_bass
            pcs = sorted({p % 12 for p in tones})
            key_index = bisect_left(key_times, at)
            if key_index == len(key_times) or key_times[key_index] != at:
                key_index -= 1
            local = keys[key_times[key_index]] if key_index >= 0 else None
            figure = None
            if local and len(pcs) >= 3:
                try:
                    target = chord_symbol(symbol) if symbol else chord.Chord(tones)
                    figure = roman.romanNumeralFromChord(target, local, preferSecondaryDominants=True).figure
                except (ValueError, TypeError, AttributeError):
                    pass
            records.append({"measure": str(bar["number"]), "start_q": str(at), "symbol": symbol,
                            "pitches": list(tones), "pitch_classes": pcs, "root_pc": root, "quality": quality,
                            "bass_pc": bass, "symbol_bass_pc": symbol_bass, "key": local.name if local else None,
                            "key_pc": local.tonic.pitchClass if local else None, "roman": figure,
                            "parts": sorted({n[3] for n in active}),
                            "events": [{"part": part, "event": index} for part, index in sorted({(n[3], n[5]) for n in active})],
                            "source": "score-chord-symbol" if symbol else "sounding-notes"})
    return records


def finding(kind, window, **evidence):
    return {"kind": kind, "measure": window["measure"], "start_q": window["start_q"],
            "parts": window["parts"], "source": window["source"], **evidence}


def harmony_findings(windows):
    classical, jazz, modern = [], [], []
    # Collapse ornamental repetitions of the same harmonic root before testing progressions.
    changes = [w for i, w in enumerate(windows) if w["root_pc"] is not None and
               (i == 0 or (w["root_pc"], w["quality"]) != (windows[i-1]["root_pc"], windows[i-1]["quality"]))]
    for w in windows:
        root, pcs, tones = w["root_pc"], w["pitch_classes"], w["pitches"]
        if len(pcs) >= 3:
            analysis = chord.Chord(pcs)
            item = finding("pitch-class-set", w, pitch_classes=pcs, prime_form=analysis.primeForm,
                           forte_class=analysis.forteClassTnI, interval_vector=analysis.intervalVector)
            if len(tones) >= 3 and all((b - a) % 12 in (5, 6) for a, b in zip(tones, tones[1:])):
                item["voicing"] = "quartal-stack-candidate"
            if sum((pc + 1) % 12 in pcs for pc in pcs) >= 2:
                item["cluster"] = True
            if len(pcs) == 6 and len({p % 2 for p in pcs}) == 1:
                item["collection"] = "whole-tone"
            if len(pcs) >= 7 and any(set(pcs) <= {(r + d) % 12 for d in (0, 1, 3, 4, 6, 7, 9, 10)} for r in range(3)):
                item["collection"] = "octatonic-candidate"
            modern.append(item)
        if root is not None and w["symbol"]:
            try:
                sc = chord_symbol(w["symbol"])
                implied = {"ninth": (9,), "11th": (9, 11), "13th": (9, 11, 13)}
                extensions = sorted({d for label, ds in implied.items() if label in sc.chordKind for d in ds} |
                                    {m.degree for m in sc.chordStepModifications if m.degree in (9, 11, 13)})
                alterations = [{"degree": mod.degree, "alter": mod.interval.chromatic.semitones}
                               for mod in sc.chordStepModifications if mod.interval.chromatic.semitones]
                if extensions or alterations:
                    jazz.append(finding("extended-voicing", w, symbol=w["symbol"],
                                        extensions=extensions, alterations=alterations))
            except (ValueError, TypeError, AttributeError):
                pass
        elif root is not None and any(p % 12 == root for p in tones):
            root_midi = min(p for p in tones if p % 12 == root)
            intervals = {p - root_midi for p in tones}
            classes = {x % 12 for x in intervals}
            if classes & {3, 4} and classes & {10, 11}:
                compounds = [{"degree": d, "alter": delta} for d, pc in ((9, 2), (11, 5), (13, 9))
                             for delta in (-1, 0, 1) if any(i >= 12 and i % 12 == pc + delta for i in intervals)
                             and (delta == 0 or ({4, 10} <= classes and (d, delta) in {(9, -1), (9, 1), (11, 1), (13, -1)}))]
                if compounds:
                    jazz.append(finding("observed-tensions-candidate", w, root=pc_name(root), compounds=compounds))

    for i, w in enumerate(changes):
        if i == 0:
            continue
        prev = changes[i - 1]
        root, old = w["root_pc"], prev["root_pc"]
        dominant = "dominant" in (prev["quality"] or "") or {4, 10} <= {(p - old) % 12 for p in prev["pitch_classes"]}
        if w["key_pc"] == root and (old - root) % 12 == 7 and prev["quality"] in ("major", "dominant-seventh"):
            soprano = max(w["pitches"], default=-1)
            perfect = prev["bass_pc"] == old and w["bass_pc"] == root and soprano >= 0 and soprano % 12 == root
            classical.append(finding("authentic-cadence-candidate", w, previous_measure=prev["measure"],
                                     perfect_conditions=perfect, bass_pc=w["bass_pc"], soprano_midi=soprano,
                                     local_key=w["key"], evidence=[prev["roman"], w["roman"]]))
        if dominant and (old - root) % 12 == 1:
            jazz.append(finding("tritone-substitution-candidate", w, from_root=pc_name(old),
                                to_root=pc_name(root), previous_measure=prev["measure"]))
        if dominant and (old - root) % 12 in (7, 1):
            guide = [(old + deg) % 12 for deg in (4, 10)]
            resolutions = [{"from_pc": p, "to_pc": q} for p in guide if p in prev["pitch_classes"]
                           for q in w["pitch_classes"] if (q - p) % 12 in (1, 11)]
            if resolutions:
                jazz.append(finding("guide-tone-resolution-candidate", w, from_measure=prev["measure"],
                                    semitone_targets=resolutions))
        if i >= 2 and dominant and (old - root) % 12 in (7, 1) and (w["quality"] or "").startswith(("major", "minor")):
            before = changes[i - 2]
            if (before["root_pc"] - root) % 12 == 2 and any(s in (before["quality"] or "")
                                                           for s in ("minor", "half-diminished")):
                jazz.append(finding("ii-V-I" if (old - root) % 12 == 7 else "ii-subV-I", w,
                                    from_measure=before["measure"], tonic=pc_name(root),
                                    roots=[pc_name(x["root_pc"]) for x in (before, prev, w)]))
    for a, b in zip(windows, windows[1:]):
        p, q = a["pitches"], b["pitches"]
        if len(p) == len(q) and len(p) >= 3:
            shifts = {y - x for x, y in zip(p, q)}
            if len(shifts) == 1 and 0 not in shifts:
                modern.append(finding("parallel-voicings", b, from_measure=a["measure"],
                                      semitones=next(iter(shifts))))
        if a["measure"] != b["measure"] and p and q and min(p) == min(q) and a["pitch_classes"] != b["pitch_classes"]:
            modern.append(finding("pedal-candidate", b, from_measure=a["measure"], midi=min(q)))
    return classical, jazz, modern


def material_findings(notes, grid):
    lanes = defaultdict(list)
    for n in notes:
        if n[6]:
            lanes[n[3], n[4]].append(n)
    movements, patterns = [], defaultdict(list)
    for (part, voice), lane in lanes.items():
        lane.sort()
        counts = Counter(n[0] for n in lane)
        # Require a single pitch at each attack for a melodic line.
        for a, b in zip(lane, lane[1:]):
            if counts[a[0]] != 1 or counts[b[0]] != 1:
                continue
            interval = b[2] - a[2]
            movements.append({"part": part, "voice": voice, "from_q": str(a[0]), "to_q": str(b[0]),
                              "from_midi": a[2], "to_midi": b[2], "semitones": interval})
        for i in range(len(lane) - 3):
            phrase = lane[i:i + 4]
            if any(counts[n[0]] != 1 for n in phrase):
                continue
            gaps = [b[0] - a[0] for a, b in zip(phrase, phrase[1:])]
            if max(gaps) > 4:
                continue
            intervals = tuple(b[2] - a[2] for a, b in zip(phrase, phrase[1:]))
            fingerprint = (intervals, tuple(g / gaps[0] for g in gaps))
            patterns[fingerprint].append({"part": part, "voice": voice, "start_q": str(phrase[0][0]),
                                          "end_q": str(phrase[-1][1]), "entry_midi": phrase[0][2],
                                          "rhythm_unit_q": str(gaps[0])})
    motives = []
    for (intervals, rhythm), entries in patterns.items():
        if len(entries) < 2:
            continue
        first = entries[0]
        for event in entries:
            event["transposition"] = event["entry_midi"] - first["entry_midi"]
            event["rhythm_ratio"] = str(Fraction(event["rhythm_unit_q"]) / Fraction(first["rhythm_unit_q"]))
        motives.append({"intervals": intervals, "relative_ioi": [str(x) for x in rhythm], "entries": entries})
    texture = []
    for bar in grid:
        start = Fraction(bar["start_q"])
        end = start + Fraction(bar["duration_q"])
        active = [n for n in notes if n[0] < end and n[1] > start]
        by_part = defaultdict(set)
        for n in active:
            by_part[n[3]].add(n[2])
        entries = Counter(n[3] for n in active if start <= n[0] < end and n[6])
        texture.append({"measure": str(bar["number"]), "start_q": str(start),
                        "attacks_by_part": dict(entries), "pitch_ranges": {p: [min(v), max(v)] for p, v in by_part.items()}})
    return movements, motives, texture


def pairwise_motion(movements):
    changes = defaultdict(list)
    for m in movements:
        changes[m["from_q"], m["to_q"]].append(m)
    results = []
    for (_, at), group in changes.items():
        for a, b in combinations(group, 2):
            first = a["from_midi"] - b["from_midi"]
            last = a["to_midi"] - b["to_midi"]
            ad, bd = a["semitones"], b["semitones"]
            if ad * bd < 0:
                kind = "contrary-motion"
            elif not ad or not bd:
                kind = "oblique-motion" if ad or bd else "retained-tones"
            elif first % 12 == last % 12 and first % 12 in (0, 7, 5) and first * last > 0:
                if abs(first) % 12 not in (0, 7):
                    continue
                kind = "parallel-octaves" if first % 12 == 0 else "parallel-fifths"
            else:
                continue
            results.append({"kind": kind, "at_q": at, "voices": [a, b], "intervals": [first, last],
                            "voice_crossing": first * last < 0})
    return results


def analyze_composition(score):
    grid, notes = measures(score), sorted(sounding_notes(score), key=lambda n: (n[0], n[2]))
    windows = harmony_windows(score, grid, notes)
    classical, jazz, modern = harmony_findings(windows)
    motion, motives, texture = material_findings(notes, grid)
    return {"schema": "composition-analysis-v1", "title": score["title"], "source": score.get("source"),
            "harmony_windows": windows,
            "classical": classical, "jazz": jazz, "modern": modern,
            "voice_motion": motion, "pairwise_voice_leading": pairwise_motion(motion),
            "motives": motives, "texture": texture}
