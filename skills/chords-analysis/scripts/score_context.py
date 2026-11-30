"""Put the same harmonic analysis on the recording's score grid."""

from copy import deepcopy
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


def write_score_xml(score, destination, pickup_padding=0):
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
    if pickup_padding:
        from lxml import etree

        document = etree.parse(str(path))
        for measure in document.findall('part/measure[@number="0"]'):
            measure.set("implicit", "yes")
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
