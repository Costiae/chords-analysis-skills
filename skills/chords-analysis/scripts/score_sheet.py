#!/usr/bin/env python3
"""Render MusicXML as a printable score with synchronized recording and MIDI playback."""

import argparse
from fractions import Fraction
import html
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
from string import Template
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.parse import quote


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


def midi_preview(midi, target, duration):
    from importlib.resources import read_binary

    import midirenderer
    import numpy as np
    import soundfile

    soundfont = read_binary("pretty_midi", "TimGM6mb.sf2")
    wave_data = midirenderer.render_wave_from(soundfont, midi.read_bytes())
    samples, sample_rate = soundfile.read(BytesIO(wave_data), dtype="float32", always_2d=True)
    length = round((duration + 0.15) * sample_rate)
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


def engrave(musicxml, *, pickup=False):
    import verovio
    from xml.etree.ElementTree import fromstring

    toolkit = verovio.toolkit()
    toolkit.setOptions({"scale": 43, "header": "none", "footer": "none",
                        "harmDist": 7 if pickup else 1,
                        "svgAdditionalAttribute": ["measure@n"]})
    if not toolkit.loadFile(str(musicxml)) or not toolkit.getPageCount():
        raise ValueError(f"Unable to engrave {musicxml.name}")
    pages = []
    for page in range(1, toolkit.getPageCount() + 1):
        svg = toolkit.renderToSVG(page)
        root_id = fromstring(svg).attrib["id"]
        # The toolkit reuses the same IDs for the SVG root and glyph definitions.
        pages.append(svg.replace(root_id, f"{root_id}-page-{page}"))
    timing = toolkit.renderToTimemap({"includeMeasures": True})
    if not timing or timing[-1]["qstamp"] <= 0:
        raise ValueError(f"No playable measures in {musicxml.name}")
    return pages, timing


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
    font = "STSong-Light" if not title.isascii() else "Helvetica"
    caption = title.replace(" · ", " - ")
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
                for name, data in re.findall(
                        r"font-family:\s*'([\w -]+)';\s*src:\s*url\(data:[^,]+,([\w+/=]+)\)",
                        style.text or ""):
                    if name not in registered_fonts:
                        embedded = OpenTypeFont(BytesIO(b64decode(data)))
                        embedded.flavor = None
                        buffer = BytesIO()
                        embedded.save(buffer)
                        buffer.seek(0)
                        pdfmetrics.registerFont(TTFont(name, buffer))
                        registered_fonts.add(name)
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
            scale = min((width - 48) / drawing.width, (height - 76) / drawing.height)
            pdf.setFont(font, 13 if page_no == 1 else 9)
            pdf.drawString(30, height - 29, caption)
            pdf.saveState()
            pdf.translate((width - drawing.width * scale) / 2, height - 40 - drawing.height * scale)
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
                 performance_midi=None, performance_start=None, midi_start_q=0):
    title = title or musicxml.stem
    directory = musicxml.parent
    pages, timing = engrave(musicxml, pickup=bool(midi_start_q))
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
    links = [("MusicXML", musicxml), ("记谱 MIDI" if performance_midi else "MIDI 文件", midi)]
    if performance_midi:
        origin = audio_map[0][1] if performance_start is None else performance_start
        performance_map = [[q, seconds - origin] for q, seconds in audio_map]
        target = directory / "audio" / f"{musicxml.stem}.performance.mp3"
        preview = midi_preview(performance_midi, target, performance_map[-1][1])
        tracks["performance"] = {"url": relative_url(preview, directory), "map": performance_map}
        links.insert(0, ("原时值 MIDI", performance_midi))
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
    data = json.dumps({"timing": timing, "tracks": tracks}, ensure_ascii=False).replace("<", "\\u003c")
    page.write_text(template.substitute(
        title=html.escape(title), data=data,
        performance_button=('<button type="button" data-mode="performance" aria-pressed="false" '
                            'disabled>原时值 MIDI</button>' if performance_midi else ''),
        midi_label="记谱 MIDI" if performance_midi else "MIDI",
        links=" ".join(f'<a href="{relative_url(path, directory)}">{label}</a>' for label, path in links),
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
                 pdf=not args.no_pdf, midi_start_q=args.midi_start_q)


if __name__ == "__main__":
    main()
