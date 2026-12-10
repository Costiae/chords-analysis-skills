"""Prepare a reading layout without changing any notation events."""

import re


PART_LABELS = {
    "Demucs vocal candidate": ("Voice", "V."),
    "Demucs bass candidate": ("Bass", "B."),
    "Guitar candidate": ("Guitar", "Gtr."),
    "Piano candidate": ("Piano", "Pno."),
    "Drum kit candidate": ("Drums", "Dr."),
    "Demucs other candidate": ("Unassigned", "Unass."),
    "Melody candidate": ("Melody", ""),
    "Bass (auto)": ("Bass", "B."),
    "Harmony (generated from symbols)": ("Harmony", "Harm."),
}


def reading_document(document):
    """Use conventional labels and keep analytical annotations off performance staves."""
    from lxml import etree

    score_parts = document.findall("part-list/score-part")
    parts = document.findall("part")
    ensemble = len(score_parts) >= 3
    keyboard = (len(parts) == 1 and len(score_parts) == 1 and parts[0].findtext("measure/attributes/staves") == "2"
                and score_parts[0].findtext("part-name") == "Piano")
    generated = any(node.text == "chords-analysis" for node in document.findall("identification/creator"))
    if not generated:
        return ensemble, keyboard

    for part in score_parts:
        label = part.find("part-name")
        if label is None:
            continue
        full = label.text or ""
        base = full.removesuffix(" (2)")
        names = PART_LABELS.get(base)
        if names is None:
            continue
        long, short = names
        suffix = " II" if base != full else ""
        label.text = long + suffix
        abbreviation = part.find("part-abbreviation")
        if abbreviation is None:
            abbreviation = etree.Element("part-abbreviation")
            part.insert(part.index(label) + 1, abbreviation)
        abbreviation.text = (short + suffix) if ensemble else ""

    for direction in document.findall(".//direction"):
        words = direction.find("direction-type/words")
        if (len(direction.findall("direction-type/*")) == 1 and words is not None
                and re.fullmatch(r"[A-G][b#]? (major|minor) \(candidate\)", words.text or "")):
            direction.getparent().remove(direction)

    if keyboard:
        # The same harmony is still in the editable source and the analysis/lead sheet.
        for harmony in document.findall(".//harmony"):
            harmony.getparent().remove(harmony)

    for part in parts[:1]:
        for index, measure in enumerate(part.findall("measure")):
            rehearsal = measure.find("direction/direction-type/rehearsal")
            if rehearsal is None or not rehearsal.text:
                continue
            rehearsal.text = rehearsal.text[0].upper() + rehearsal.text[1:]
            rehearsal.set("enclosure", "rectangle")
            rehearsal.set("font-weight", "bold")
            direction = rehearsal.getparent().getparent()
            if (index and direction.findtext("offset", "0") == "0"
                    and not any(node.tag in ("note", "forward", "backup") for node in direction.itersiblings(preceding=True))):
                line = measure.find("print")
                if line is None:
                    line = etree.Element("print")
                    measure.insert(0, line)
                line.set("new-system", "yes")
    return ensemble, keyboard


def engraving_options(ensemble, keyboard):
    common = {"scale": 43, "header": "none", "footer": "none", "breaks": "smart",
              "breaksNoWidow": True, "minLastJustification": .65, "spacingSystem": 9,
              "pageMarginLeft": 55, "pageMarginRight": 55,
              "svgAdditionalAttribute": ["measure@n"]}
    if ensemble:
        return {**common, "pageWidth": 2550, "pageHeight": 3606, "spacingStaff": 8,
                "spacingSystem": 9, "condense": "auto", "condenseTempoPages": True,
                "spacingLinear": .18, "spacingNonLinear": .55, "harmDist": 3}
    if keyboard:
        return {**common, "spacingBraceGroup": 11, "spacingSystem": 12, "condense": "none",
                "spacingLinear": .30, "spacingNonLinear": .65}
    return {**common, "spacingSystem": 14, "spacingLinear": .30, "spacingNonLinear": .68,
            "measureMinWidth": 27, "harmDist": 5}


def space_harmony_symbols(svg):
    """Give colliding chord labels a higher row at their original rhythmic x position."""
    from lxml import etree

    root = etree.fromstring(svg.encode("utf-8"))
    groups = root.xpath('.//*[local-name()="g" and contains(@class, " bounding-box")]')

    def bounds(node):
        boxes = []
        for rect in node.xpath('.//*[local-name()="g" and contains(@class, " bounding-box")]/*[local-name()="rect"]'):
            x, y, width, height = (float(rect.get(key)) for key in ("x", "y", "width", "height"))
            boxes.append((x, y, x + width, y + height))
        if boxes:
            return (min(b[0] for b in boxes), min(b[1] for b in boxes),
                    max(b[2] for b in boxes), max(b[3] for b in boxes))
        return None

    for system in root.findall('.//{*}g[@class="system"]'):
        occupied = [box for node in system.xpath('.//*[local-name()="g" and (@class="reh" or @class="tempo")]')
                    if (box := bounds(node)) is not None]
        harms = [(box, node) for node in system.findall('.//{*}g[@class="harm"]')
                 if (box := bounds(node)) is not None]
        for (left, top, right, bottom), node in sorted(harms, key=lambda entry: entry[0]):
            # Text has a single anchor on its beat. Use another row only when the
            # original row overlaps real text from the same system.
            for shift in (0, -460, -920, -1380):
                adjusted = (left, top + shift, right, bottom + shift)
                if any(not (right + 90 <= a or b + 90 <= left or bottom + shift <= c or d <= top + shift)
                       for a, c, b, d in occupied):
                    continue
                if shift:
                    node.set("transform", f"translate(0, {shift}) {node.get('transform', '')}".strip())
                occupied.append(adjusted)
                break
    for group in groups:
        group.getparent().remove(group)
    return etree.tostring(root, encoding="unicode")
