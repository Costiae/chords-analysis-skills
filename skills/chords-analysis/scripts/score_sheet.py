#!/usr/bin/env python3
"""Render MusicXML as a printable score with synchronized recording and MIDI playback."""

import argparse
from copy import deepcopy
from fractions import Fraction
import html
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
from string import Template
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import quote

from i18n import add_language_argument, language_for, translator
from score_layout import engraving_options, reading_document, space_harmony_symbols


def relative_url(path, directory):
    return quote(Path(os.path.relpath(path.resolve(), directory.resolve())).as_posix())


def midi_timeline(path, end_q, start_q=0):
    from mido import MidiFile, merge_tracks, tick2second

    midi = MidiFile(str(path))
    if midi.type == 2 or midi.ticks_per_beat <= 0:
        raise ValueError("MIDI playback requires a shared quarter-note timing track")
    resolution = midi.ticks_per_beat
    end_tick = (end_q + start_q) * resolution
    start_tick = round(start_q * resolution)
    tempo = 500000
    tick = seconds = 0
    anchors = [(0, 0.0, tempo)]
    pitched = False
    for message in merge_tracks(midi.tracks):
        tick += message.time
        seconds += tick2second(message.time, resolution, tempo)
        if message.type == "note_on" and message.velocity:
            pitched = True
        if message.type == "set_tempo" and tick < end_tick:
            tempo = message.tempo
            if anchors[-1][0] == tick:
                anchors[-1] = (tick, seconds, tempo)
            else:
                anchors.append((tick, seconds, tempo))
        elif message.type == "set_tempo":
            tempo = message.tempo
    last_tick, last_time, last_tempo = anchors[-1]
    end_time = last_time + tick2second(end_tick - last_tick, resolution, last_tempo)
    first_tick, first_time, first_tempo = next(anchor for anchor in reversed(anchors) if anchor[0] <= start_tick)
    start_time = first_time + tick2second(start_tick - first_tick, resolution, first_tempo)
    points = [[0, start_time]]
    points.extend([(at - start_tick) / resolution, t] for at, t, _ in anchors if at > start_tick)
    return [*points, [end_q, end_time]], pitched


def transcode_audio(src, dst, *options):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dst.parent) as work:
        temporary = Path(work) / dst.name
        subprocess.run([ffmpeg, "-nostdin", "-loglevel", "error", "-i", str(src),
                        "-map", "0:a:0", "-map_metadata", "-1", *options, str(temporary)], check=True)
        temporary.replace(dst)
    return True


def recording_preview(audio, directory, name):
    target = directory / "audio" / f"{name}.recording.mp3"
    if target.is_file() and target.stat().st_mtime_ns >= audio.stat().st_mtime_ns:
        return target
    if transcode_audio(audio, target, "-c:a", "libmp3lame", "-b:a", "160k"):
        return target
    return audio


def render_midi_audio(midi_data):
    from importlib.resources import read_binary

    import midirenderer
    import soundfile

    soundfont = read_binary("pretty_midi", "TimGM6mb.sf2")
    return midirenderer.render_wave_from(soundfont, midi_data)


def write_audio_preview(samples, sample_rate, target, duration):
    import numpy as np
    import soundfile

    length = round((duration + .15) * sample_rate)
    if length > len(samples):
        samples = np.pad(samples, ((0, length - len(samples)), (0, 0)))
    peak = np.max(np.abs(samples))
    if peak > 0:
        samples *= 0.75 / peak
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as work:
        wave = Path(work) / (target.stem + ".wav")
        soundfile.write(wave, samples, sample_rate)
        if transcode_audio(wave, target, "-c:a", "libmp3lame", "-b:a", "128k"):
            return target
        fallback = target.with_suffix(".wav")
        wave.replace(fallback)
        return fallback


def midi_preview(midi, target, duration):
    import soundfile

    samples, rate = soundfile.read(BytesIO(render_midi_audio(midi.read_bytes())),
                                   dtype="float32", always_2d=True)
    return write_audio_preview(samples, rate, target, duration)


def hybrid_vocal_preview(midi, vocal, origin, target, duration):
    """Keep the performance MIDI accompaniment and substitute the aligned vocal stem."""
    from math import gcd

    from mido import MidiFile
    import numpy as np
    from scipy.signal import resample_poly
    import soundfile

    from mix_balance import integrated_loudness

    file = MidiFile(midi, charset="utf-8")
    vocals = [track for track in file.tracks if track.name == "vocals"]
    if not vocals:
        raise ValueError("Hybrid preview requires a MIDI vocal track")
    conductor = [track for track in file.tracks if all(message.is_meta for message in track)]
    accompaniment = [track for track in file.tracks if track.name != "vocals"]

    def render(tracks):
        buffer = BytesIO()
        MidiFile(type=1, ticks_per_beat=file.ticks_per_beat, charset="utf-8", tracks=tracks).save(file=buffer)
        return render_midi_audio(buffer.getvalue())

    backing, rate = soundfile.read(BytesIO(render(accompaniment)), dtype="float32", always_2d=True)
    recorded, recorded_rate = soundfile.read(vocal, dtype="float32", always_2d=True)
    divisor = gcd(rate, recorded_rate)
    if recorded_rate != rate:
        recorded = resample_poly(recorded, rate // divisor, recorded_rate // divisor, axis=0)
    ffmpeg = shutil.which("ffmpeg")
    original_midi = render([*conductor, *vocals])
    if ffmpeg:
        rendered_level = integrated_loudness(ffmpeg, "pipe:0", original_midi)
        recorded_level = integrated_loudness(ffmpeg, vocal)
        if min(rendered_level, recorded_level) <= -69:
            raise ValueError("Hybrid playback needs audible vocal tracks")
        gain = 10 ** ((rendered_level - recorded_level) / 20)
    else:
        voice, _ = soundfile.read(BytesIO(original_midi), dtype="float32", always_2d=True)
        gain = float(np.sqrt(np.mean(voice ** 2) / max(1e-12, np.mean(recorded ** 2))))
    start = round(origin * rate)
    length = max(len(backing), round((duration + .15) * rate))
    result = np.zeros((length, backing.shape[1]), dtype=np.float32)
    result[:len(backing)] = backing
    dst, src = max(0, -start), max(0, start)
    count = min(length - dst, len(recorded) - src)
    if count > 0:
        result[dst:dst + count] += recorded[src:src + count] * gain
    return write_audio_preview(result, rate, target, duration)


def space_pedal_signs(svg):
    """Space overlapping SMuFL down/up glyphs without moving their score events."""
    if "#E655-" not in svg:
        return svg
    from lxml import etree

    root = etree.fromstring(svg.encode("utf-8"))
    changed = False
    for measure in root.findall('.//{*}g[@class="measure"]'):
        start = None
        for mark in measure.findall('{*}g[@class="pedal"]'):
            use = mark.find(".//{*}use")
            if use is None:
                start = None
                continue
            glyph = use.get("{http://www.w3.org/1999/xlink}href", "")
            position = re.fullmatch(r"translate\((-?\d+), (-?\d+)\)(.*)", use.get("transform", ""))
            if glyph.startswith(("#E650-", "#E651-")) and position:
                start = use, position, 560 if glyph.startswith("#E650-") else 420
            elif glyph.startswith("#E655-") and start and position:
                first, origin, clearance = start
                gap = int(position[1]) - int(origin[1])
                if origin[2] == position[2] and gap < clearance:
                    shift = (clearance - gap + 1) // 2
                    first.set("transform", f"translate({int(origin[1]) - shift}, {origin[2]}){origin[3]}")
                    use.set("transform", f"translate({int(position[1]) + shift}, {position[2]}){position[3]}")
                    changed = True
                start = None
    return etree.tostring(root, encoding="unicode") if changed else svg


PEDAL_RETAKE_ANCHOR = "\u2063\u2063"
PEDAL_GLYPH_CODE = "E650"


def prepare_pedal_rendering(document):
    """Prepare pedal brackets for the SVG renderer's position pass."""
    from lxml import etree

    changes = document.findall('.//direction-type/pedal[@type="change"][@line="yes"]')
    starts = document.findall('.//direction-type/pedal[@type="start"][@line="yes"][@sign="yes"]')
    labels = [direction for direction in document.findall(".//direction[@id]")
              if direction.get("id").startswith("damper-start-label-")]
    if not changes and not starts and not labels:
        return False
    # Verovio can lose a continuing pedal span when importing a change.
    # Let it place the uninterrupted line and the retake's horizontal anchor.
    for mark in changes:
        anchor = etree.Element("words")
        anchor.text = PEDAL_RETAKE_ANCHOR
        mark.getparent().replace(mark, anchor)
    # Render the native hook alone and place its SMuFL sign after layout.
    for mark in starts:
        mark.set("sign", "no")
    for label in labels:
        label.getparent().remove(label)
    return bool(starts or labels)


def load_pedal_glyph(resources, font):
    """Read the keyboardPedalPed outline and bounds from the engraving font."""
    from lxml import etree

    for family in (font, "Bravura"):
        path = resources / family / f"{PEDAL_GLYPH_CODE}.xml"
        if path.is_file():
            metrics = etree.parse(str(resources / f"{family}.xml")).find(f'g[@c="{PEDAL_GLYPH_CODE}"]')
            bounds = tuple(float(metrics.get(key)) for key in ("x", "y", "w", "h"))
            return etree.parse(str(path)).getroot(), bounds
    raise ValueError("The engraving fonts are missing the SMuFL pedal sign")


def staff_clearance(system):
    """Read the lowest staff rule and the vertical stems that may hang below it."""
    pattern = re.compile(r"M\s*(-?\d+)\s+(-?\d+)\s+L\s*(-?\d+)\s+(-?\d+)")
    staff_rules = [pattern.fullmatch(path.get("d", "")) for path in
                   system.findall('.//{*}g[@class="staff"]/{*}path')]
    floor = max((int(line[2]) for line in staff_rules if line and line[2] == line[4]), default=None)
    stem_rules = [pattern.fullmatch(path.get("d", "")) for path in
                  system.findall('.//{*}g[@class="stem"]/{*}path')]
    stems = [(int(line[1]), max(int(line[2]), int(line[4])))
             for line in stem_rules if line and line[1] == line[3]]
    return floor, stems


def draw_pedal_marks(svg, *, pedal_glyph=None):
    """Place the SMuFL sign left of opening hooks and draw retakes on the line."""
    if pedal_glyph is None and PEDAL_RETAKE_ANCHOR not in svg:
        return svg
    from lxml import etree

    root = etree.fromstring(svg.encode("utf-8"))
    glyph_id = None
    if pedal_glyph is not None:
        outline, bounds = pedal_glyph
        outline = deepcopy(outline)
        namespace = etree.QName(root).namespace
        for node in outline.iter():
            node.tag = f"{{{namespace}}}{etree.QName(node).localname}"
        glyph_id = f"{PEDAL_GLYPH_CODE}-{root.get('id', 'score')}-pedal-start"
        outline.set("id", glyph_id)
        defs = root.find("{*}defs")
        if defs is None:
            defs = etree.Element(f"{{{namespace}}}defs")
            root.insert(0, defs)
        defs.append(outline)
    for system in root.findall('.//{*}g[@class="system"]'):
        floor, stems = staff_clearance(system) if glyph_id else (None, ())
        pedal_drop = 0
        positions = []
        for label in system.findall(".//{*}text"):
            if "".join(label.itertext()).strip() == PEDAL_RETAKE_ANCHOR:
                positions.append(int(label.get("x")))
                direction = label.getparent()
                direction.getparent().remove(direction)
        lines = []
        for pedal in system.findall(".//{*}g"):
            if not pedal.get("class", "").startswith("pedal"):
                continue
            segments = [r for r in pedal.findall("{*}rect") if int(r.get("width")) > int(r.get("height"))]
            if not segments:
                continue
            left = min(int(r.get("x")) for r in segments)
            right = max(int(r.get("x")) + int(r.get("width")) for r in segments)
            lines.append((pedal, segments, left, right))

        for pedal, segments, left, right in lines:
            width = int(segments[0].get("height"))
            y = int(segments[0].get("y")) + width // 2
            namespace = etree.QName(pedal).namespace
            if glyph_id and pedal.get("class") == "pedal":
                opening = next((r for r in pedal.findall("{*}rect")
                                if int(r.get("x")) == left and int(r.get("height")) > int(r.get("width"))), None)
                if opening is not None:
                    previous_end = max((stop for _, _, start, stop in lines if start < left), default=0)
                    gx, gy, glyph_width, glyph_height = bounds
                    height = 280
                    scale = height / glyph_height
                    bottom = y + 10
                    if left - previous_end < glyph_width * scale + 72:
                        bottom = int(opening.get("y")) - 25
                    tx = left - 54 - (gx + glyph_width) * scale
                    ty = bottom + gy * scale
                    obstructions = [at for x, at in stems if tx + gx * scale - 15 <= x <= left - 39]
                    if floor is not None:
                        obstructions.append(floor)
                    if obstructions:
                        pedal_drop = max(pedal_drop, max(obstructions) + 40 - (bottom - height))
                    etree.SubElement(pedal, f"{{{namespace}}}use", {
                        "class": "pedal-start-label", "aria-label": "Ped",
                        "{http://www.w3.org/1999/xlink}href": f"#{glyph_id}",
                        "transform": f"translate({tx:.3f}, {ty:.3f}) scale({scale:.6f})"})
            retakes = [x for x in sorted(set(positions)) if left <= x <= right]
            if not retakes:
                continue
            # Span the existing line, retaining the engraver's vertical end bars.
            points = [f"M {left} {y}"]
            for i, x in enumerate(retakes):
                before = retakes[i - 1] if i else left
                after = retakes[i + 1] if i + 1 < len(retakes) else right
                half = min(90, (x - before) // 2, (after - x) // 2)
                points.append(f"L {x - half} {y} L {x} {y - 100} L {x + half} {y}")
            points.append(f"L {right} {y}")
            for segment in segments:
                pedal.remove(segment)
            etree.SubElement(pedal, f"{{{namespace}}}path", {
                "class": "pedal-retakes", "d": " ".join(points),
                "fill": "none", "stroke": "black", "stroke-width": str(width)})
        if pedal_drop:
            for pedal, _, _, _ in lines:
                previous = pedal.get("transform", "")
                pedal.set("transform", f"translate(0, {pedal_drop}) {previous}".rstrip())
    return etree.tostring(root, encoding="unicode")


def engrave(musicxml):
    import verovio
    from lxml import etree
    from xml.etree.ElementTree import fromstring

    toolkit = verovio.toolkit()
    document = etree.parse(str(musicxml)) if musicxml.suffix.lower() in (".musicxml", ".xml") else None
    ensemble, keyboard = reading_document(document) if document is not None else (False, False)
    options = engraving_options(ensemble, keyboard)
    space_chords = (document is not None and not ensemble and not keyboard
                    and document.find(".//harmony") is not None)
    if space_chords:
        options.update(svgBoundingBoxes=True, pageMarginTop=110)
    toolkit.setOptions(options)
    label_starts = prepare_pedal_rendering(document) if document is not None else False
    loaded = (toolkit.loadData(etree.tostring(document, encoding="unicode"))
              if document is not None else toolkit.loadFile(str(musicxml)))
    if not loaded or not toolkit.getPageCount():
        raise ValueError(f"Unable to engrave {musicxml.name}")
    pedal_glyph = (load_pedal_glyph(Path(toolkit.getResourcePath()), toolkit.getOptions()["font"])
                   if label_starts else None)
    pages = []
    for page in range(1, toolkit.getPageCount() + 1):
        svg = toolkit.renderToSVG(page)
        if space_chords:
            svg = space_harmony_symbols(svg)
        svg = draw_pedal_marks(space_pedal_signs(svg), pedal_glyph=pedal_glyph)
        root_id = fromstring(svg).attrib["id"]
        # The toolkit reuses the same IDs for the SVG root and glyph definitions.
        pages.append(svg.replace(root_id, f"{root_id}-page-{page}"))
    timing = toolkit.renderToTimemap({"includeMeasures": True})
    if not timing or timing[-1]["qstamp"] <= 0:
        raise ValueError(f"No playable measures in {musicxml.name}")
    return pages, timing, ensemble


def write_pdf(pages, destination, title):
    from base64 import b64decode
    import re

    from fontTools.ttLib import TTFont as OpenTypeFont
    from lxml import etree
    from reportlab.graphics import renderPDF
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas
    from svglib.svglib import svg2rlg

    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    name, _, subtitle = title.partition(" · ")
    subtitle = subtitle.replace(" · ", " - ")
    title_font = "Helvetica-Bold" if name.isascii() else "STSong-Light"
    detail_font = "Helvetica" if subtitle.isascii() else "STSong-Light"
    width, height = A4
    svg_ns = "{http://www.w3.org/2000/svg}"
    registered_fonts = set()
    with TemporaryDirectory(dir=destination.parent) as work:
        temporary = Path(work) / destination.name
        pdf = canvas.Canvas(str(temporary), pagesize=A4)
        pdf.setTitle(title)
        for page_no, svg in enumerate(pages, start=1):
            root = etree.fromstring(svg.encode("utf-8"))
            for style in root.findall(f"{svg_ns}style"):
                for family, data in re.findall(
                        r"font-family:\s*'([\w -]+)';\s*src:\s*url\(data:[^,]+,([\w+/=]+)\)",
                        style.text or ""):
                    if family not in registered_fonts:
                        embedded = OpenTypeFont(BytesIO(b64decode(data)))
                        embedded.flavor = None
                        buffer = BytesIO()
                        embedded.save(buffer)
                        buffer.seek(0)
                        pdfmetrics.registerFont(TTFont(family, buffer))
                        registered_fonts.add(family)
            # The engraver nests the viewBox in a viewport that SVG-to-PDF does not scale.
            inner = root.find(f"{svg_ns}svg")
            if inner is not None:
                root.set("viewBox", inner.get("viewBox"))
                root.set("color", inner.get("color", "black"))
                index = root.index(inner)
                root.remove(inner)
                root[index:index] = list(inner)
            position_pdf_text(root, svg_ns, registered_fonts)
            drawing = svg2rlg(BytesIO(etree.tostring(root)))
            top = 62 if page_no == 1 and subtitle else 48 if page_no == 1 else 34
            scale = min((width - 52) / drawing.width, (height - top - 28) / drawing.height)
            if page_no == 1:
                size = min(21, 21 * (width - 60) / max(1, pdfmetrics.stringWidth(name, title_font, 21)))
                pdf.setFont(title_font, size)
                pdf.drawCentredString(width / 2, height - 30, name)
                if subtitle:
                    pdf.setFont(detail_font, 10)
                    pdf.drawCentredString(width / 2, height - 47, subtitle)
            else:
                pdf.setFont(title_font, 9)
                pdf.drawString(29, height - 21, name)
            pdf.saveState()
            pdf.translate((width - drawing.width * scale) / 2, height - top - drawing.height * scale)
            pdf.scale(scale, scale)
            renderPDF.draw(drawing, pdf, 0, 0)
            pdf.restoreState()
            pdf.setFont("Helvetica", 8)
            pdf.drawRightString(width - 30, 22, f"{page_no} / {len(pages)}")
            pdf.showPage()
        pdf.save()
        temporary.replace(destination)
    return destination


def position_pdf_text(root, ns, embedded_fonts):
    from reportlab.pdfbase.pdfmetrics import stringWidth

    # Verovio uses a zero-size parent and sized text spans. Give PDF conversion
    # explicit positions so that chord accidentals and tempo symbols advance.
    for text in root.iter(f"{ns}text"):
        fragments = []
        for span in text.iter(f"{ns}tspan"):
            if not span.text or not span.text.strip():
                continue
            size = float(span.get("font-size", "0").removesuffix("px"))
            if not size:
                continue
            family = span.get("font-family")
            if family not in embedded_fonts:
                family = "Times-Roman"
                if any(ord(char) >= 0x2E80 for char in span.text):
                    family = "STSong-Light"
                    span.set("font-family", family)
            fragments.append((span, stringWidth(span.text, family, size)))
        anchor = text.get("text-anchor", "start")
        if len(fragments) < 2 or anchor != "start":
            continue
        x = float(text.get("x", "0"))
        for span, width in fragments:
            x = float(span.get("x", str(x)))
            span.set("x", str(x))
            x += width


def export_sheet(musicxml, midi=None, audio=None, audio_start=0.0, title=None,
                 recording_name=None, pdf=True, musescore_bin=None, audio_map=None,
                 performance_midi=None, performance_start=None, midi_start_q=0, *,
                 vocal_stem=None, lang=None):
    lang = language_for(lang)
    tr = translator(lang)
    title = title or musicxml.stem
    directory = musicxml.parent
    pages, timing, wide = engrave(musicxml)
    end_q = timing[-1]["qstamp"]
    if midi is None:
        midi = musicxml.with_suffix(".mid")
        if not midi.is_file():
            from music21 import converter
            converter.parse(str(musicxml), forceSource=True).write("midi", fp=midi)
    midi_map, pitched = midi_timeline(midi, end_q, midi_start_q)
    if audio_map is None:
        audio_map = [[q, seconds + audio_start] for q, seconds in midi_map]
    tracks = {}
    if audio is not None:
        preview = recording_preview(audio, directory, recording_name or musicxml.stem)
        tracks["original"] = {"url": relative_url(preview, directory), "map": audio_map}
    if pitched:
        target = directory / "audio" / f"{musicxml.stem}.midi.mp3"
        preview = midi_preview(midi, target, midi_map[-1][1])
        tracks["midi"] = {"url": relative_url(preview, directory), "map": midi_map}

    files = []
    notation_label = tr("Notation MIDI", "记谱 MIDI")
    performance_label = tr("Performance MIDI", "原时值 MIDI")
    links = [("MusicXML", musicxml), (notation_label if performance_midi else tr("MIDI file", "MIDI 文件"), midi)]
    if performance_midi:
        origin = audio_map[0][1] if performance_start is None else performance_start
        performance_map = [[q, seconds - origin] for q, seconds in audio_map]
        target = directory / "audio" / f"{musicxml.stem}.performance.mp3"
        preview = midi_preview(performance_midi, target, performance_map[-1][1])
        tracks["performance"] = {"url": relative_url(preview, directory), "map": performance_map}
        links.insert(0, (performance_label, performance_midi))
        if vocal_stem:
            target = directory / "audio" / f"{musicxml.stem}.hybrid.mp3"
            try:
                preview = hybrid_vocal_preview(performance_midi, vocal_stem, origin, target, performance_map[-1][1])
            except (ImportError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                print(f"[WARN] Could not make hybrid vocal preview: {exc}", file=sys.stderr)
            else:
                tracks["hybrid"] = {"url": relative_url(preview, directory), "map": performance_map}
    if pdf:
        destination = musicxml.with_suffix(".pdf")
        rendered = []
        if musescore_bin:
            from score_pdf import previews
            rendered = previews([musicxml], musescore_bin)
        if not rendered:
            try:
                rendered = [write_pdf(pages, destination, title)]
            except (ImportError, OSError, ValueError) as exc:
                print(f"[WARN] PDF export failed for {musicxml.name}: {exc}", file=sys.stderr)
                from score_pdf import previews
                rendered = previews([musicxml], musescore_bin)
        files.extend(rendered)
        if rendered:
            links.insert(0, ("PDF", destination))
    page = musicxml.with_suffix(".sheet.html")
    template = Template(Path(__file__).with_name("score_sheet.html").read_text(encoding="utf-8"))
    labels = {
        "play": tr("Play", "播放"),
        "pause": tr("Pause", "暂停"),
        "playError": tr("Unable to play audio.", "无法播放音频。"),
        "noTracks": tr("No playable tracks are available.", "没有可播放的音轨。"),
        "loadError": tr("Audio could not load.", "音频加载失败。"),
        "noOriginal": tr("No recording is attached to this score.", "此谱未附原曲。"),
        "noMidi": tr("This score has no playable MIDI notes.", "此谱没有可发声的 MIDI 音符。"),
        "pickup": tr("Pickup measure", "弱起小节"),
        "measure": tr("Measure {number}", "第 {number} 小节"),
        "seek": tr("Seek to {measure}", "跳至{measure}"),
    }
    data = json.dumps({"timing": timing, "tracks": tracks, "labels": labels},
                      ensure_ascii=False).replace("<", "\\u003c")
    page.write_text(template.substitute(
        lang=lang, title=html.escape(title), data=data, play=html.escape(labels["play"]),
        downloads=tr("Downloads", "下载"), source_label=tr("Playback source", "播放来源"),
        original=tr("Recording", "原曲"), position_label=tr("Score position", "谱面位置"),
        staff_label=tr("Staff notation", "五线谱"),
        score_class="score-wide" if wide else "",
        performance_button=('<button type="button" data-mode="performance" aria-pressed="false" '
                            f'disabled>{html.escape(performance_label)}</button>' if performance_midi else ''),
        hybrid_button=('<button type="button" data-mode="hybrid" aria-pressed="false" disabled>'
                       + tr("Recorded vocal + MIDI", "原唱 + MIDI") + "</button>") if "hybrid" in tracks else "",
        midi_label=html.escape(notation_label) if performance_midi else "MIDI",
        links=" ".join(f'<a href="{relative_url(path, directory)}">{html.escape(label)}</a>' for label, path in links),
        pages="\n".join(f'<article class="score-page">{svg}</article>' for svg in pages),
    ), encoding="utf-8")
    files.insert(0, page)
    print(page, flush=True)
    return files


def export_previews(musicxml, **options):
    """Keep editable output usable when rendering dependencies are unavailable."""
    try:
        return export_sheet(musicxml, **options)
    except (ImportError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"[WARN] Sheet preview failed for {musicxml.name}: {exc}", file=sys.stderr)
        if options.get("pdf", True):
            from score_pdf import previews
            return previews([musicxml], options.get("musescore_bin"))
        return []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("musicxml", type=Path)
    parser.add_argument("--midi", type=Path, help="A MIDI file matching the engraved score")
    parser.add_argument("--midi-start-q", type=Fraction, default=0,
                        help="Leading MIDI-only silence in quarter-note units")
    parser.add_argument("--audio", type=Path, help="A recording aligned to the score tempo map")
    parser.add_argument("--audio-start", type=float, default=0, help="Recording time of the first barline")
    parser.add_argument("--title")
    parser.add_argument("--no-pdf", action="store_true")
    add_language_argument(parser)
    args = parser.parse_args()
    if args.midi_start_q < 0:
        parser.error("--midi-start-q must be nonnegative")
    midi = args.midi or args.musicxml.with_suffix(".mid")
    if args.midi is not None or midi.is_file():
        from performance_midi import check_score_midi

        try:
            check_score_midi(args.musicxml, midi, args.midi_start_q)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    export_sheet(args.musicxml, args.midi, args.audio, args.audio_start, args.title,
                 pdf=not args.no_pdf, midi_start_q=args.midi_start_q, lang=args.lang)


if __name__ == "__main__":
    main()
