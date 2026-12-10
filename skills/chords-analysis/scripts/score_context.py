"""Put the same harmonic analysis on the recording's score grid."""

from bisect import bisect_right
from collections import defaultdict
from copy import deepcopy
from fractions import Fraction
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory


QUALITY_TO_M21 = {
    "maj": "", "min": "m", "dim": "dim", "aug": "aug",
    "maj7": "maj7", "min7": "m7", "7": "7", "hdim7": "m7b5", "dim7": "dim7",
    "sus2": "sus2", "sus4": "sus4", "6": "6", "min6": "m6", "maj6": "6",
    "minmaj7": "mMaj7",
    # 扩展语汇(music21 figure 写法)
    "9": "9", "maj9": "maj7add9", "min9": "m9",
    "11": "11", "min11": "m11",
    "13": "13", "maj13": "maj7add13", "min13": "m13",
    "7b9": "7b9", "7#9": "7#9", "7#11": "7#11", "7b13": "7b13",
    "7b5": "7b5", "7#5": "7#5", "aug7": "aug7",
    "maj7#11": "maj7#11", "maj7#5": "maj7#5",
    "add9": "add9", "madd9": "madd9", "6/9": "6add9", "7sus4": "7sus4",
}

def split_label(label):
    """'Bb:maj7/F' -> ('Bb','maj7','F');'F:6/9' -> ('F','6/9',None)。"""
    body, bass = (label, None)
    if "/" in label:
        cand_body, cand_bass = label.rsplit("/", 1)
        if len(cand_bass) in (1, 2) and cand_bass[0] in "ABCDEFG" and all(
                ch in "#b♯♭" for ch in cand_bass[1:]):
            body, bass = cand_body, cand_bass
    root, qual = body.split(":", 1) if ":" in body else (body, "maj")
    return root, qual, bass


def simple_label(label):
    """扩展和弦的降级写法:13 -> 7,m9 -> m7,maj9 -> maj7,供排版库解析失败时回退。"""
    root, qual, bass = split_label(label)
    if qual.startswith("min") or qual == "madd9":
        q2 = "min7" if qual in ("min9", "min11", "min13") else "min"
    elif qual.startswith("maj") or qual in ("add9", "6/9"):
        q2 = "maj7" if qual in ("maj9", "maj13", "maj7#11", "maj7#5") else "maj"
    elif qual in ("9", "11", "13", "7b9", "7#9", "7#11", "7b13",
                  "7b5", "7#5", "aug7"):
        q2 = "7"
    elif qual == "7sus4":
        q2 = "sus4"
    else:
        q2 = "maj"
    return f"{root}:{q2}" + (f"/{bass}" if bass else "")


def to_m21_symbol(label):
    """'Bb:maj7/F' -> 'B-maj7/F'。music21 用 '-' 表示降号根音。"""
    root, qual, bass = split_label(label)
    def m21_root(name):
        return name.replace("♭", "b").replace("♯", "#").replace("b", "-")
    suffix = QUALITY_TO_M21.get(qual, "")
    fig = f"{m21_root(root)}{suffix}"
    if bass:
        fig += "/" + m21_root(bass)
    return fig


def key_positions(analysis, grid, bar_count):
    song = analysis.get("song") or {}
    sections = (analysis.get("structure") or {}).get("segments") or []
    first = next((s["key"] for s in sections if s.get("key_source") == "estimated" and s.get("key")), None)
    entries = {grid.positions[0]: first or song.get("key")}
    changes = song.get("key_changes")
    changes = ([(change["time"], change["to"]) for change in changes] if changes is not None
               else [(s["start"], s["key"]) for s in sections if s.get("key")])
    for seconds, label in changes:
        position = grid.quant(seconds)
        if position is not None and position < grid.positions[bar_count]:
            entries[position] = label
    result = []
    for position, label in sorted(entries.items()):
        if label and (not result or result[-1][1] != label):
            result.append((position, label))
    return result


def notation_key(label):
    from music21.key import Key

    root, mode = label.split()
    return Key(root.replace("♭", "-").replace("♯", "#").replace("b", "-"), mode)


def add_key_context(measures, grid, entries, show_text=False):
    from music21.expressions import TextExpression

    for position, label in entries:
        bar = grid.bar_of(position)
        offset = position - grid.positions[bar]
        measures[bar].insert(offset, notation_key(label))
        if show_text:
            measures[bar].insert(offset, TextExpression(f"{label} (candidate)"))


def add_harmony_context(measures, grid, analysis, materials=None):
    from music21.exceptions21 import Music21Exception
    from music21.expressions import RehearsalMark
    from music21.harmony import ChordSymbol

    end = grid.positions[len(measures)]
    material_at = {round(s["start"], 2): s.get("material")
                   for s in (materials or {}).get("segments", [])}
    for section in (analysis.get("structure") or {}).get("segments", []):
        label = section.get("label") or section.get("name")
        position = grid.quant(section["start"])
        if not label or label in ("start", "end") or position is None or position >= end:
            continue
        material = material_at.get(round(section["start"], 2))
        bar = grid.bar_of(position)
        text = f"{label} ({material})" if material and material != "-" else label
        measures[bar].insert(position - grid.positions[bar], RehearsalMark(text))

    seen = set()
    for chord in analysis.get("chords", []):
        label = chord["label"]
        position = grid.quant(chord["start"])
        if label == "N" or position is None or position >= end or (position, label) in seen:
            continue
        seen.add((position, label))
        for figure in dict.fromkeys((to_m21_symbol(label), to_m21_symbol(simple_label(label)))):
            try:
                symbol = ChordSymbol(figure)
            except (ValueError, Music21Exception):
                continue
            bar = grid.bar_of(position)
            measures[bar].insert(position - grid.positions[bar], symbol)
            break


def group_eighth_triplets(document, pickup_padding):
    """Coalesce duplicate MusicXML brackets for a complete 3:2 quarter beat."""
    changed = False
    for part in document.findall("part"):
        divisions, beat_type = 1, "4"
        for measure in part.findall("measure"):
            divisions = int(measure.findtext("attributes/divisions", str(divisions)))
            beat_type = measure.findtext("attributes/time/beat-type", beat_type)
            if beat_type != "4":
                continue
            cursor = pickup_padding if measure.get("number") == "0" else 0
            groups = defaultdict(list)
            for event in measure:
                duration = Fraction(int(event.findtext("duration", "0")), divisions)
                if event.tag == "note" and event.find("chord") is None:
                    beat = int(cursor)
                    if (duration in (Fraction(1, 3), Fraction(2, 3))
                            and cursor + duration <= beat + 1
                            and event.findtext("time-modification/actual-notes") == "3"
                            and event.findtext("time-modification/normal-notes") == "2"):
                        key = event.findtext("staff", "1"), event.findtext("voice", "1"), beat
                        groups[key].append((cursor, duration, event))
                    cursor += duration
                elif event.tag in ("backup", "forward"):
                    cursor += -duration if event.tag == "backup" else duration
            complete = defaultdict(list)
            for (staff, voice, beat), group in groups.items():
                end = beat
                for start, span, _ in group:
                    if start != end:
                        break
                    end += span
                if end != beat + 1:
                    continue
                complete[staff, voice].append((beat, [event for _, _, event in group]))
            for lane in complete.values():
                for _, series in groupby(enumerate(sorted(lane)), key=lambda item: item[1][0] - item[0]):
                    beats = [events for _, (_, events) in series]
                    changed = set_triplet_boundaries(beats) or changed
    return changed


def set_triplet_boundaries(beats):
    """Rebuild bracket endpoints where the export split or straddled full beats."""
    from lxml import etree

    marks = [[mark for note in beat for mark in note.findall("notations/tuplet")] for beat in beats]
    start = beats[0][0].find("notations/tuplet[@type='start']")
    stop = beats[-1][-1].find("notations/tuplet[@type='stop']")
    all_marks = [mark for group in marks for mark in group]
    starts = sum(mark.get("type") == "start" for mark in all_marks)
    stops = sum(mark.get("type") == "stop" for mark in all_marks)
    if (start is None or stop is None or starts != stops or starts + stops != len(all_marks)
            or len({mark.get("number", "1") for mark in all_marks}) != 1):
        return False
    begin, finish = deepcopy(start), deepcopy(stop)
    begin.set("bracket", "yes")
    changed = False
    for beat, old in zip(beats, marks):
        first, last = beat[0], beat[-1]
        if old == [first.find("notations/tuplet[@type='start']"),
                   last.find("notations/tuplet[@type='stop']")]:
            continue
        for mark in old:
            mark.getparent().remove(mark)
        for note, mark in ((first, begin), (last, finish)):
            container = note.find("notations")
            if container is None:
                container = etree.SubElement(note, "notations")
            container.append(deepcopy(mark))
        changed = True
    return changed


def damper_brackets(damper, first, last):
    """Use a single bracket with retakes for brief lifts, measured in quarter notes."""
    retake_gap = Fraction(1, 3)
    minimum_bracket = Fraction(1, 5)
    marks = []
    down = False
    for event in damper:
        time, pressed = event["time"], event["value"] >= 64
        if pressed and not down:
            if marks and time - marks[-1][0] <= retake_gap:
                marks[-1] = time, "change"
            else:
                marks.append((time, "start"))
        elif down and not pressed:
            marks.append((time, "stop"))
        down = pressed
    for i in range(1, len(marks)):
        start, start_kind = marks[i - 1]
        end, end_kind = marks[i]
        if start_kind == "start" and end_kind == "stop" and end - start < minimum_bracket:
            # A tiny isolated tap needs room for both vertical ends of the line.
            start = max(first, min(start, last - minimum_bracket))
            marks[i - 1] = start, "start"
            marks[i] = min(start + minimum_bracket, last), "stop"
    return marks


def add_damper_directions(document, damper, positions):
    """Write visual brackets and precise playback controls below the grand staff."""
    from lxml import etree

    measures = document.findall("part/measure")
    if len(measures) != len(positions) - 1 or len(document.findall("part")) != 1:
        raise ValueError("Damper directions require one piano part on the shared score grid")
    divisions = 1
    staff = "1"
    anchors = []
    for measure in measures:
        divisions = int(measure.findtext("attributes/divisions", str(divisions)))
        staff = measure.findtext("attributes/staves", staff)
        index = next((i for i, node in enumerate(measure) if node.tag in ("note", "backup", "forward")),
                     len(measure))
        anchors.append((divisions, staff, index))

    inserted = defaultdict(int)
    controls = [(event["time"], None, event["value"]) for event in damper]
    directions = [(time, kind, None) for time, kind in damper_brackets(damper, positions[0], positions[-1])]
    for time, kind, value in sorted(controls + directions, key=lambda item: item[0]):
        bar = min(bisect_right(positions, time) - 1, len(measures) - 1)
        division, staff, index = anchors[bar]
        offset = str(round((time - positions[bar]) * division))
        if kind:
            element = etree.Element("direction", placement="below")
            direction_type = etree.SubElement(element, "direction-type")
            etree.SubElement(direction_type, "pedal", type=kind, line="yes",
                             sign="yes" if kind == "start" else "no")
            etree.SubElement(element, "offset").text = offset
            etree.SubElement(element, "staff").text = staff
        else:
            level = "yes" if value == 127 else "no" if value == 0 else f"{value * 100 / 127:.6f}"
            element = etree.Element("sound", {"damper-pedal": level})
            etree.SubElement(element, "offset").text = offset
        measures[bar].insert(index + inserted[bar], element)
        inserted[bar] += 1


def add_playback_tempos(document, tempos, positions):
    from lxml import etree

    for mark in document.xpath(".//direction[direction-type/metronome]"):
        mark.getparent().remove(mark)
    measures = document.findall("part")[0].findall("measure")
    divisions = 1
    anchors = []
    for measure in measures:
        divisions = int(measure.findtext("attributes/divisions", str(divisions)))
        first_note = next((i for i, node in enumerate(measure) if node.tag in ("note", "backup", "forward")),
                          len(measure))
        anchors.append((divisions, first_note))
    inserted = defaultdict(int)
    for q, tempo in tempos:
        position = q + positions[0]
        bar = bisect_right(positions, position + 1e-8) - 1
        divisions, index = anchors[bar]
        bpm = 60_000_000 / tempo
        direction = etree.Element("direction")
        kind = etree.SubElement(direction, "direction-type")
        if q == 0:
            mark = etree.SubElement(kind, "metronome")
            etree.SubElement(mark, "beat-unit").text = "quarter"
            etree.SubElement(mark, "per-minute").text = str(round(bpm))
        else:
            etree.SubElement(kind, "other-direction", {"print-object": "no"})
        etree.SubElement(direction, "sound", tempo=f"{bpm:.9f}")
        delta = round((position - positions[bar]) * divisions)
        elements = [direction]
        if delta:
            # An explicit position survives import when no note starts at the tempo anchor.
            forward, backup = etree.Element("forward"), etree.Element("backup")
            for element in (forward, backup):
                etree.SubElement(element, "duration").text = str(delta)
            elements = [forward, direction, backup]
        start = index + inserted[bar]
        for i, element in enumerate(elements, start):
            measures[bar].insert(i, element)
        inserted[bar] += len(elements)


def write_score_xml(score, destination, pickup_padding=0, *, damper=(), positions=(), drum_kit=False, tempos=()):
    from lxml import etree
    from music21 import clef, stream
    from music21.stream.makeNotation import makeTupletBrackets

    # The score already has measured notes and per-head ties. Automatic
    # consolidation can collapse a chord while another head changes pitch.
    notation = deepcopy(score)
    for part in notation.parts:
        measures = list(part.getElementsByClass(stream.Measure))
        first = measures[0]
        if first.clef is None:
            opening_clef = part.getElementsByClass(clef.Clef).first()
            if opening_clef is not None:
                first.clef = opening_clef
        if not part.streamStatus.haveAccidentalsBeenMade():
            part.makeAccidentals(inPlace=True)
        part.makeBeams(inPlace=True)
        for measure in measures:
            for voice in measure.voices or (measure,):
                makeTupletBrackets(voice, inPlace=True)
    path = notation.write("musicxml", fp=destination, makeNotation=False)
    document = etree.parse(str(path))
    regrouped = group_eighth_triplets(document, pickup_padding)
    if drum_kit:
        from drums import annotate_drum_staff

        if not annotate_drum_staff(document):
            raise ValueError("The score is missing its drum staff")
    if damper:
        add_damper_directions(document, damper, positions)
    if tempos:
        add_playback_tempos(document, tempos, positions)
    if pickup_padding:
        for measure in document.findall('part/measure[@number="0"]'):
            measure.set("implicit", "yes")
    if pickup_padding or regrouped or damper or drum_kit or tempos:
        document.write(str(path), encoding="utf-8", xml_declaration=True)
    return path


def write_score_midi(score, destination, pickup_padding=0):
    from music21.harmony import ChordSymbol

    playback = deepcopy(score)
    playback.remove(list(playback.recurse().getElementsByClass(ChordSymbol)), recurse=True)
    if not pickup_padding:
        playback.write("midi", fp=destination)
        return

    from mido import MidiFile

    # Keep the first complete measure on a MIDI downbeat without padding the engraved score.
    destination = Path(destination)
    with TemporaryDirectory(dir=destination.parent) as temporary:
        source = Path(temporary) / destination.name
        playback.write("midi", fp=source)
        midi = MidiFile(source)
        padding_ticks = round(pickup_padding * midi.ticks_per_beat)
        for track in midi.tracks:
            for message in track:
                if message.time or message.type in ("note_on", "note_off", "control_change"):
                    message.time += padding_ticks
                    break
        midi.save(source)
        source.replace(destination)
