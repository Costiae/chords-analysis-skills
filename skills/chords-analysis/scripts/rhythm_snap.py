"""Refine transcribed events using measured beats and independent acoustic attacks."""

from bisect import bisect_left
from collections import Counter, defaultdict
from itertools import combinations
import sys
from typing import NamedTuple

from motif_rhythm import refine_motifs
from score_grid import PIANO_HAND_SPLIT


RHYTHM_STRUCT_SUFFIX = ".rhythm.struct.json"
ATTACK_FLOOR = 0.65
STRONG_ATTACK = 0.85
MAX_ONSET_MOVE = 0.030
MAX_CHORD_SPREAD = 0.025
BEAT_TOLERANCE = 0.055


def upper_attack_groups(notes, grid, triplets):
    """Group right-hand attacks by the same rhythmic slots used for engraving."""
    groups = defaultdict(list)
    for note in sorted(notes, key=lambda event: event["start"]):
        if note["midi"] >= PIANO_HAND_SPLIT:
            slot = grid.quant(note["start"], triplets)
            if slot is not None:
                groups[slot].append(note)
    return [group for _, group in sorted(groups.items())]


def connect_upper_attacks(notes, grid):
    """Build legato key releases from the next right-hand attack group."""
    groups = upper_attack_groups(notes, grid, grid.triplet_beats(notes))
    if not groups:
        return []
    group_ends = [group[0]["start"] for group in groups[1:]]
    group_ends.append(max(note["end"] for note in groups[-1]))
    changes = []
    for group, end in zip(groups, group_ends):
        next_attacks = {}
        for note in reversed(group):
            key = note["stem"], note["midi"]
            target = next_attacks.get(key, end)
            next_attacks[key] = note["start"]
            if target > note["start"] and abs(target - note["end"]) > 1e-6:
                changes.append({"stem": note["stem"], "midi": note["midi"],
                                "note_start": note["start"], "field": "end",
                                "from": note["end"], "to": target})
    return changes


class Beat(NamedTuple):
    position: int
    start: float
    end: float
    downbeat: bool

    def phase(self, time):
        return (time - self.start) / (self.end - self.start)


def measured_beats(grid):
    """Exclude interpolated bars, the pickup, and meters without quarter pulses."""
    result = []
    for bar in grid.measured_bars:
        if grid.signatures[bar][1] != 4:
            continue
        seconds, positions = grid.timing(bar)
        for index, (start, end) in enumerate(zip(seconds, seconds[1:])):
            position = positions[index]
            if position == int(position) and positions[index + 1] - position == 1:
                result.append(Beat(int(position), start, end, index == 0))
    return result


def acoustic_attacks(audio):
    """Detect independent recording onsets using the bundled 100 Hz CNN."""
    from madmom.features.onsets import CNNOnsetProcessor
    from scipy.signal import find_peaks

    activations = CNNOnsetProcessor()(str(audio))
    peaks, _ = find_peaks(activations, height=ATTACK_FLOOR, distance=3)
    return [(int(frame) / 100, float(activations[frame])) for frame in peaks]


def attach_attacks(notes, attacks):
    groups = defaultdict(list)
    for index, note in enumerate(notes):
        onset = note["start"]
        left = bisect_left(attacks, onset - MAX_ONSET_MOVE)
        right = bisect_left(attacks, onset + MAX_ONSET_MOVE)
        if right - left == 1:
            groups[left].append(index)
    return groups


def triplet_beats(beats, attacks, strengths, groups):
    """Classify full triplets and infer late offbeats only in recurring patterns."""
    votes, full = {}, set()
    for beat in beats:
        left = bisect_left(attacks, beat.start + 0.12 * (beat.end - beat.start))
        right = bisect_left(attacks, beat.end - 0.12 * (beat.end - beat.start))
        inside = range(left, right)
        if not inside or any(strengths[i] < STRONG_ATTACK or i not in groups for i in inside):
            continue
        phases = [beat.phase(attacks[i]) for i in inside]
        if len(phases) == 2 and all(abs(p - slot) <= BEAT_TOLERANCE
                                    for p, slot in zip(phases, (1 / 3, 2 / 3))):
            full.add(beat.position)
        elif len(phases) == 1 and abs(phases[0] - 2 / 3) <= BEAT_TOLERANCE:
            votes[beat.position] = True
        elif all(abs(p - round(p * 4) / 4) <= BEAT_TOLERANCE for p in phases):
            votes[beat.position] = False

    # A chord contributes one vote. Each candidate must also have its own
    # matching attack, so a straight beat inside a swung phrase stays straight.
    for beat, late in votes.items():
        if not late:
            continue
        local = [votes[q] for q in range(beat - 6, beat + 7) if q in votes]
        support = sum(local)
        if support >= 3 and 4 * support >= 3 * len(local):
            full.add(beat)
    return full


def snap_notes(notes, grid, attacks, pedals=()):
    """Return revised events, confirmed triplet-beat times, and a per-note audit."""
    beats = measured_beats(grid)
    evidence = sorted((time, strength) for time, strength in attacks if strength >= ATTACK_FLOOR)
    if not beats or not evidence:
        return notes, [], []
    attack_times, strengths = zip(*evidence)
    groups = attach_attacks(notes, attack_times)
    groups = {i: indices for i, indices in groups.items()
              if max(notes[j]["start"] for j in indices) - min(notes[j]["start"] for j in indices)
              <= MAX_CHORD_SPREAD}
    triplets = triplet_beats(beats, attack_times, strengths, groups)
    by_position = {beat.position: beat for beat in beats}
    matching_slots = defaultdict(list)
    for attack, indices in groups.items():
        if strengths[attack] < STRONG_ATTACK:
            continue
        acoustic = attack_times[attack]
        position = grid.time_to_pos(acoustic)
        beat = by_position.get(int(position)) if position is not None else None
        if beat is None:
            continue
        divisions = grid.subdivisions(beat.position, triplets)
        phase = beat.phase(acoustic)
        slot = round(phase * divisions) / divisions
        if abs(phase - slot) > BEAT_TOLERANCE:
            continue
        if divisions == 4 and any(abs(phase - third) <= BEAT_TOLERANCE for third in (1/3, 2/3)):
            continue  # Both grids explain this attack; keep its detected timing.
        target = beat.end if slot == 1 else beat.start + slot * (beat.end - beat.start)
        boundary = beat if slot == 0 else by_position.get(beat.position + 1) if slot == 1 else None
        matching_slots[target].append((acoustic, indices, boundary))

    proposed_starts = {}
    on_downbeat = {}
    for target, matches in matching_slots.items():
        if len(matches) != 1:
            continue
        acoustic, indices, boundary = matches[0]
        if boundary and boundary.downbeat:
            on_downbeat.setdefault(boundary.start, []).extend(indices)
        for i in indices:
            if abs(notes[i]["start"] - target) <= MAX_ONSET_MOVE:
                proposed_starts[i] = (target, acoustic)

    # A short common release just after a new downbeat can be the pedal
    # damping several older pitches together. Require a new chord, sustained
    # pedal, and at least three distinct carried pitches with similar endings.
    possible_releases = {}
    for time, indices in on_downbeat.items():
        new_pitches = defaultdict(set)
        for i in indices:
            new_pitches[notes[i]["stem"]].add(notes[i]["midi"])
        for pedal in pedals:
            stem, up = pedal["stem"], pedal["end"]
            if len(new_pitches[stem]) < 2 or not (pedal["start"] <= time - 0.08 and 0.04 <= up - time <= 0.24):
                continue
            carried = [i for i, note in enumerate(notes)
                       if note["stem"] == stem and note["midi"] not in new_pitches[stem]
                       and note["start"] <= time - 0.12 and note["end"] >= time + 0.045
                       and abs(note["end"] - up) <= 0.055]
            if len({notes[i]["midi"] for i in carried}) >= 3:
                for i in carried:
                    note = notes[i]
                    possible_releases[i] = {"stem": stem, "midi": note["midi"], "note_start": note["start"],
                                            "field": "end", "from": note["end"],
                                            "to": time, "pedal_up": up}
    selected = select_cluster_releases(notes, grid, possible_releases.values(), triplets)
    releases = {(edit["stem"], edit["midi"], edit["note_start"]): edit for edit in selected}

    lanes = defaultdict(list)
    for i, note in enumerate(notes):
        lanes[note["stem"], note["midi"]].append(i)
    revised = list(notes)
    changes = []
    for lane in lanes.values():
        previous_end = 0
        for i in sorted(lane, key=lambda j: notes[j]["start"]):
            note = notes[i]
            start, end = note["start"], note["end"]
            identity = {"stem": note["stem"], "midi": note["midi"], "note_start": start}
            release = releases.get((note["stem"], note["midi"], start))
            if release is not None:
                end = release["to"]
                changes.append(release)
            target, acoustic = proposed_starts.get(i, (start, start))
            if previous_end <= target <= end - 0.025 and abs(target - start) >= 0.001:
                changes.append({**identity, "field": "start",
                                "from": start, "to": target, "acoustic_attack": acoustic})
                start = target
            if start != note["start"] or end != note["end"]:
                revised[i] = {**note, "start": start, "end": end}
            previous_end = end

    return revised, [b.start for b in beats if b.position in triplets], changes


def select_cluster_releases(notes, grid, changes, triplets=()):
    """Select supported releases that break clusters of carried seconds."""
    by_note = {(edit["stem"], edit["midi"], edit["note_start"]): edit for edit in changes}
    if not by_note:
        return []
    triplets = set(triplets) | grid.triplet_beats(notes)
    cut = {key: grid.quant(edit["to"], triplets) for key, edit in by_note.items()}
    starts_by_staff = defaultdict(lambda: defaultdict(list))
    for note in notes:
        span = grid.note_span(note["start"], note["end"], triplets)
        if span is not None:
            stem, pitch = note["stem"], note["midi"]
            start, end = span
            starts_by_staff[stem, pitch >= PIANO_HAND_SPLIT][start].append(((stem, pitch, note["start"]), end))
    conflicts = []
    for starts in starts_by_staff.values():
        active = []
        for at, attacks in sorted(starts.items()):
            active = [(key, end) for key, end in active if end > at]
            active.extend(attacks)
            new = {key for key, _ in attacks}
            ordered = sorted((key for key, _ in active), key=lambda key: key[1])
            for group in combinations(ordered, 3):
                left, middle, right = (key[1] for key in group)
                if not (1 <= middle - left <= 2 and 1 <= right - middle <= 2
                        and new.intersection(group)):
                    continue
                options = {key for key in group if key not in new and cut.get(key) is not None
                           and cut[key] <= at}
                if options:
                    conflicts.append(options)

    # Prefer the release that breaks the most stacks, then the smallest cut.
    # Enumerating every triple also covers a stack that survives removing one
    # of the inner notes of a chromatic run.
    selected = []
    while conflicts:
        coverage = Counter(key for options in conflicts for key in options)
        key = min(coverage, key=lambda key: (
            -coverage[key], by_note[key]["from"] - by_note[key]["to"], key))
        selected.append(by_note[key])
        conflicts = [options for options in conflicts if key not in options]
    return selected


def refine_pedal_releases(notes, grid, attacks, pedals, reference):
    """Refine supported carries in dense seconds that form around new attacks."""
    evidence = sorted(time for time, strength in attacks if strength >= STRONG_ATTACK)
    if not evidence or not pedals:
        return []
    groups = attach_attacks(notes, evidence)
    boundaries = []
    for index, members in sorted(groups.items()):
        first = min(notes[i]["start"] for i in members)
        if abs(first - evidence[index]) <= .018:
            position = grid.quant(evidence[index])
            if position is not None:
                boundaries.append((first, position, evidence[index]))
    boundaries.sort()
    boundary_times = [time for time, _, _ in boundaries]
    by_pitch = defaultdict(list)
    reattacks = defaultdict(list)
    for note in reference:
        by_pitch[note["stem"], note["midi"]].append(note)
    for note in notes:
        reattacks[note["stem"], note["midi"]].append(note["start"])

    changes = []
    for pedal in pedals:
        stem, down, up = pedal["stem"], pedal["start"], pedal["end"]
        sustained = [note for note in notes if note["stem"] == stem and note["start"] < up
                     and note["end"] > down]
        common_release = [note for note in sustained if abs(note["end"] - up) <= .055]
        if len({note["midi"] for note in common_release}) < 3:
            continue
        for note in sustained:
            start, end, pitch = note["start"], note["end"], note["midi"]
            # A same-pitch reattack can truncate a pedal-held tail before the
            # pedal-up that ends the other notes.
            capped = any(0 <= next_start - end <= .035 and next_start < up
                         for next_start in reattacks[stem, pitch])
            if note not in common_release and not capped:
                continue
            matches = [other for other in by_pitch[stem, pitch]
                       if abs(other["start"] - start) <= .042]
            if len(matches) != 1:
                continue
            release = matches[0]["end"]
            position = grid.quant(release)
            if position is None or end - release < .075:
                continue
            index = bisect_left(boundary_times, release - .09)
            candidates = [(at, peak) for at, slot, peak in boundaries[index:]
                          if slot == position and abs(at - release) <= .09
                          and down < at < up and start + .09 <= at <= end - .10]
            if len(candidates) != 1:
                continue
            target, peak = candidates[0]
            changes.append({"stem": stem, "midi": pitch, "note_start": start,
                            "field": "end", "from": end, "to": target,
                            "pedal_up": up, "reference_end": release, "acoustic_attack": peak})
    return select_cluster_releases(notes, grid, changes)


def review_recording(notes, structure, grid, audio, source_sha256=None, pedals=(), *, motifs_only=False):
    """Build the shared rhythm data used when engraving the revised MIDI."""
    from separation import source_id

    report = {"status": "skipped", "changes": []}
    result = {**structure, "rhythm_snap": report}
    stems = {n["stem"] for n in notes}
    if stems not in ({"mix"}, {"piano"}):
        report["reason"] = "onsets cannot be attributed to separate stems from the mix"
    elif audio is None or not audio.is_file():
        report["reason"] = "recording unavailable"
    elif len(structure.get("downbeats") or ()) < 2 or not measured_beats(grid):
        report["reason"] = "no measured quarter beats"
    else:
        try:
            if source_sha256 and source_id(audio) != source_sha256:
                report["reason"] = "recording differs from the transcription source"
                return notes, result
            attacks = acoustic_attacks(audio)
        except Exception as exc:
            report["reason"] = f"acoustic onset detection failed: {exc}"
            print(f"[WARN] Rhythm snap skipped: {exc}", file=sys.stderr)
        else:
            revised, triplets, changes = notes, [], []
            if not motifs_only:
                revised, triplets, changes = snap_notes(notes, grid, attacks, pedals)
            beats = measured_beats(grid)
            existing = set(triplets) | set(structure.get("reviewed_triplet_beats") or ())
            revised, supported, motif_edits, recurrence = refine_motifs(
                revised, grid, beats, attacks, (beat.position for beat in beats if beat.start in existing))
            triplets = sorted(set(triplets) | {beat.start for beat in beats if beat.position in supported})
            changes.extend(motif_edits)
            result["reviewed_triplet_beats"] = sorted(set(structure.get("reviewed_triplet_beats") or ())
                                                       | set(triplets))
            report.update(status="applied" if changes or triplets else "no-supported-edits",
                          changes=changes, triplet_beats=triplets, motif_recurrence=recurrence)
            return revised, result
    return notes, result
