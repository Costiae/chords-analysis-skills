"""Review one MIDI track's releases against independent notes and aligned stems."""

import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

import numpy as np

from note_articulation import pitch_envelopes
from performance_midi import write_performance_edits


ONSET_TOLERANCE = .075
MIN_MOVE = .075
MAX_MOVE = .45
REFERENCE_WINDOW = .12
STEM_AGREEMENT = .065
FRAME = .01


def supported_decay(trace, attack, old_release, search_start, search_end):
    """Find a pitch-level drop bracketed by a sounding note and a quiet tail."""
    a, old, lo, hi = (round(t / FRAME) for t in (attack, old_release, search_start, search_end))
    attack_level = float(np.quantile(trace[a + 1:a + 14], .8))
    if attack_level < max(1e-6, .08 * np.quantile(trace, .99)):
        return None
    candidates = []
    for position in range(max(lo, a + 9), min(hi + 1, len(trace) - 9)):
        before = float(np.median(trace[position - 6:position]))
        after = float(np.quantile(trace[position + 2:position + 9], .75))
        if before < .24 * attack_level or after > min(before * .48, .27 * attack_level):
            continue
        if position > old + 5:
            bridge = trace[old:position - 4]
            if np.quantile(bridge, .2) < .17 * attack_level:
                continue
        elif position < old - 9 and np.quantile(trace[position + 3:old], .85) > .30 * attack_level:
            continue
        candidates.append(((before - after) / attack_level, position))
    return FRAME * max(candidates)[1] if candidates else None


def reviewed_clip(notes, reference, waveforms, sample_rate, clip_start):
    """Propose release edits in recording seconds and count reasons to abstain."""
    hop = round(sample_rate * FRAME)
    if not math.isclose(hop / sample_rate, FRAME):
        raise ValueError("Stem analysis needs a sample rate divisible by 100")
    clip_end = clip_start + len(waveforms[0]) / sample_rate
    active = [note for note in notes if clip_start + .18 <= note["start"] < clip_end - .18]
    pitches = {note["midi"] for note in active}
    traces = [pitch_envelopes(waveform, sample_rate, hop, pitches) for waveform in waveforms]
    existing, observed = defaultdict(list), defaultdict(list)
    for note in notes:
        existing[note["midi"]].append(note["start"])
    for match in reference:
        observed[match["midi"]].append(match)

    changes, decisions = [], Counter()
    for note in active:
        start, old, pitch = note["start"], note["end"], note["midi"]
        matches = [match for match in observed[pitch] if abs(match["start"] - start) <= ONSET_TOLERANCE]
        if len(matches) != 1 or sum(abs(t - matches[0]["start"]) <= ONSET_TOLERANCE
                                    for t in existing[pitch]) != 1:
            decisions["no_unique_attack_match"] += 1
            continue
        expected = matches[0]["end"]
        if abs(expected - old) < MIN_MOVE:
            decisions["already_close"] += 1
            continue
        following = min((t for t in existing[pitch] + [n["start"] for n in observed[pitch]] if
                         t > start and t != matches[0]["start"]), default=clip_end)
        lo = max(start + .10, expected - REFERENCE_WINDOW, old - MAX_MOVE)
        hi = min(following - .085, clip_end - .11, expected + REFERENCE_WINDOW, old + MAX_MOVE)
        if expected > old:
            lo = max(lo, old + MIN_MOVE)
        else:
            hi = min(hi, old - MIN_MOVE)
        if lo > hi or old > clip_end - .10 or old - start < .05:
            decisions["outside_safe_range"] += 1
            continue

        releases = [supported_decay(by_pitch[pitch], start - clip_start, old - clip_start,
                                    lo - clip_start, hi - clip_start) for by_pitch in traces]
        if any(t is None for t in releases) or max(releases) - min(releases) > STEM_AGREEMENT:
            decisions["no_agreement_in_stems"] += 1
            continue
        target = clip_start + median(releases)
        changes.append({"midi": pitch, "note_start": start, "from": old, "to": target,
                        "reference_attack": matches[0]["start"], "reference_release": expected,
                        "stem_releases": [round(clip_start + t, 6) for t in releases]})
        decisions["edited"] += 1
    return changes, dict(decisions)


def aligned_waveforms(paths):
    import soundfile as sf
    from scipy.signal import resample_poly

    sample_rate = 22000
    waves = []
    for path in paths:
        wave, rate = sf.read(path, dtype="float32", always_2d=True)
        divisor = math.gcd(sample_rate, rate)
        # Keep the strongest channel, since downmixing can cancel pitch components.
        channel = np.argmax(np.mean(wave * wave, axis=0))
        waves.append(resample_poly(wave[:, channel], sample_rate // divisor, rate // divisor))
    counts = [len(wave) for wave in waves]
    if min(counts) < sample_rate or max(counts) - min(counts) > sample_rate * FRAME:
        raise ValueError("Stem WAVs must cover the same aligned excerpt")
    return [wave[:min(counts)] for wave in waves], sample_rate


def note_events(instrument, origin):
    return [{"start": float(note.start) + origin, "end": float(note.end) + origin,
             "midi": note.pitch} for note in instrument.notes]


def review_file(source, settings, directory):
    from pretty_midi import PrettyMIDI

    stem = settings["track"]
    clock = settings["performance_audio_start"]
    tracks = [track for track in PrettyMIDI(str(source)).instruments if track.name == stem and not track.is_drum]
    if len(tracks) != 1:
        raise ValueError(f"Expected one pitched track named {stem!r}")
    notes = note_events(tracks[0], clock)
    changes = {}
    excerpts = []
    for clip in settings["excerpts"]:
        paths = [directory / value for value in clip["stem_audio"]]
        if len({path.resolve() for path in paths}) != len(paths) or len(paths) < 2:
            raise ValueError("An excerpt needs at least two distinct aligned stem WAVs")
        waveforms, sample_rate = aligned_waveforms(paths)
        instruments = PrettyMIDI(str(directory / clip["reference_midi"])).instruments
        if len(instruments) != 1 or instruments[0].is_drum:
            raise ValueError("Reference MIDI must contain one pitched track")
        reference = note_events(instruments[0], clip["reference_audio_start"])
        start = clip["audio_start"]
        edits, counts = reviewed_clip(notes, reference, waveforms, sample_rate, start)
        for edit in edits:
            key = edit["midi"], edit["note_start"]
            if key in changes:
                raise ValueError("Review excerpts overlap at an edited note")
            changes[key] = edit
        excerpts.append({**clip, "duration": len(waveforms[0]) / sample_rate,
                         "decisions": counts, "changes": edits})
    return list(changes.values()), {"track": stem, "performance_audio_start": clock, "excerpts": excerpts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("performance", type=Path, help="Existing recording-aligned MIDI")
    parser.add_argument("settings", type=Path, help="JSON describing a track and its aligned reference excerpts")
    parser.add_argument("output", type=Path, help="Revised performance MIDI")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if len({p.resolve() for p in (args.performance, args.settings, args.output, args.report)}) != 4:
        parser.error("The source, settings, output and report must be distinct files")
    settings = json.loads(args.settings.read_text(encoding="utf-8"))
    changes, report = review_file(args.performance, settings, args.settings.parent)
    with TemporaryDirectory(dir=args.output.parent) as temporary:
        midi = Path(temporary) / args.output.name
        write_performance_edits(args.performance, midi, changes, settings["performance_audio_start"],
                                allow_release_extension=True, track_name=settings["track"])
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        midi.replace(args.output)
    print(f"{args.output} ({len(changes)} release edits)")


if __name__ == "__main__":
    main()
