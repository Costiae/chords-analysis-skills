"""Use independently audible occurrences of an upper-line motif to corroborate rhythm."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from fractions import Fraction
from itertools import combinations
from typing import NamedTuple


MOTIF_NOTES = 5
MAX_GAP_DIFFERENCE = .24  # quarters
MAX_PHASE_DIFFERENCE = .065
MAX_MOTIF_MOVE = .040  # seconds, with both local and repeated attack evidence
MIN_MOTIF_MOVE = .005  # half a frame of the 100 Hz attack detector
ATTACK_MATCH = .030


class Attack(NamedTuple):
    time: float
    position: float
    pitch: int
    note: int
    members: tuple


def upper_attacks(notes, grid, peaks):
    """Assign each note to at most one audible attack and retain its upper pitch."""
    times = [t for t, _ in peaks]
    groups = defaultdict(list)
    for index, note in enumerate(notes):
        start = note["start"]
        nearby = times[bisect_left(times, start - ATTACK_MATCH):bisect_right(times, start + ATTACK_MATCH)]
        ranked = sorted((abs(time - start), time) for time in nearby)
        if ranked and (len(ranked) == 1 or ranked[1][0] - ranked[0][0] >= .007):
            groups[ranked[0][1]].append(index)
    line = []
    for time, indices in sorted(groups.items()):
        position = grid.time_to_pos(time)
        if position is None:
            continue
        strongest = max(notes[i].get("velocity", 1) for i in indices)
        eligible = [i for i in indices if notes[i].get("velocity", 1) >= .55 * strongest]
        top = max(eligible, key=lambda i: (notes[i]["midi"], notes[i].get("velocity", 1)))
        line.append(Attack(time, position, notes[top]["midi"], top, tuple(indices)))
    return line


def matched_motifs(line):
    """Match transposable windows by four anchors around a possibly varying note."""
    groups = defaultdict(list)
    for i in range(len(line) - MOTIF_NOTES + 1):
        window = line[i:i + MOTIF_NOTES]
        anchors = tuple(window[j].pitch - window[0].pitch for j in (1, 3, 4))
        gaps = tuple(b.position - a.position for a, b in zip(window, window[1:]))
        if len({event.pitch for event in window}) >= 3 and min(gaps) >= .15 and max(gaps) <= 2.5:
            groups[anchors].append((window, gaps))
    for group in groups.values():
        for (left, left_gaps), (right, right_gaps) in combinations(group, 2):
            if left[-1].time >= right[0].time:
                continue
            if all(abs(a - b) <= MAX_GAP_DIFFERENCE for a, b in zip(left_gaps, right_gaps)):
                yield left, right


def refine_motif_releases(notes, grid, peaks, pedals, references):
    """Recover a key-up when a repeat and a reference agree on the next attack."""
    if not pedals or not references:
        return []
    strong = [(t, strength) for t, strength in peaks if strength >= .85]
    line = upper_attacks(notes, grid, strong)
    aligned = set()
    for left, right in matched_motifs(line):
        if right[2].pitch - left[2].pitch == right[0].pitch - left[0].pitch:
            aligned.update(zip(left[:-1], left[1:], right[:-1], right[1:]))

    indexes = []
    for reference in references:
        by_pitch = defaultdict(list)
        for event in reference["notes"]:
            by_pitch[event["stem"], event["midi"]].append(event)
        indexes.append((reference.get("engine"), by_pitch))

    def reference_release(index, note, target):
        matches = [event for event in index.get((note["stem"], note["midi"]), ())
                   if abs(event["start"] - note["start"]) <= .045]
        return len(matches) == 1 and abs(matches[0]["end"] - target) <= .070

    proposals = defaultdict(list)
    triplets = grid.triplet_beats(notes)
    for a, successor, b, peer_successor in sorted(aligned):
        gap = successor.position - a.position
        peer_gap = peer_successor.position - b.position
        if abs(gap - peer_gap) > .11:
            continue
        for event, after, peer, peer_after in ((a, successor, b, peer_successor),
                                              (b, peer_successor, a, successor)):
            note, other = notes[event.note], notes[peer.note]
            target = notes[after.note]["start"]
            peer_target = notes[peer_after.note]["start"]
            start_slot, cutoff = grid.quant(note["start"], triplets), grid.quant(target, triplets)
            if (note["stem"] != other["stem"] or start_slot is None or cutoff is None
                    or not Fraction(1, 3) <= cutoff - start_slot <= 1
                    or note["end"] - target < .14 or abs(other["end"] - peer_target) > .065):
                continue
            pedal = next((p for p in pedals if p["stem"] == note["stem"]
                          and p["start"] < target < p["end"] - .12
                          and abs(p["end"] - note["end"]) <= .055), None)
            if pedal is None:
                continue
            sources = [name for name, index in indexes
                       if reference_release(index, note, target)
                       and reference_release(index, other, peer_target)]
            if sources:
                proposals[event.note].append({
                    "stem": note["stem"], "midi": note["midi"], "note_start": note["start"],
                    "field": "end", "from": note["end"], "to": target,
                    "pedal_up": pedal["end"], "acoustic_attack": after.time,
                    "motif_peer": peer.time, "motif_peer_release": other["end"],
                    "reference_engines": sources})

    return [edits[0] for edits in proposals.values() if len({e["to"] for e in edits}) == 1]


def bracketed_third(window, beats):
    """Estimate an offbeat using surrounding audible beat attacks as anchors."""
    left, middle, right = window
    q = round(left.position)
    beat = beats.get(q)
    if (beat is None or abs(left.position - q) > .12 or abs(right.position - q - 1) > .12):
        return None
    phase = (middle.time - left.time) / (right.time - left.time)
    third = Fraction(round(phase * 3), 3)
    if third in (Fraction(1, 3), Fraction(2, 3)) and abs(phase - third) <= .055:
        return beat, third, phase
    return None


def supported_slot(event, beat, phase, notes, times):
    slot = beat.start + float(phase) * (beat.end - beat.start)
    if abs(slot - event.time) > MAX_MOTIF_MOVE:
        return None
    # Keep the edited attack attributable to the same acoustic peak on reruns.
    margin = ATTACK_MATCH - MIN_MOTIF_MOVE
    target = min(max(slot, event.time - margin), event.time + margin)
    nearby = times[bisect_left(times, target - ATTACK_MATCH):bisect_right(times, target + ATTACK_MATCH)]
    if any(time != event.time and abs(time - target) - abs(event.time - target) < .007 for time in nearby):
        return None
    starts = [notes[i]["start"] for i in event.members]
    if max(starts) - min(starts) > .025 or any(abs(t - target) > MAX_MOTIF_MOVE for t in starts):
        return None
    # A new division applies to the whole beat. Reject conflicting straight attacks.
    inner = times[bisect_left(times, beat.start):bisect_left(times, beat.end)]
    for time in inner:
        value = beat.phase(time)
        if .12 < value < .88:
            slot_phase = Fraction(round(value * 3), 3)
            if abs(value - slot_phase) > .077 or (time != event.time and slot_phase == phase):
                return None
    return target


def refine_motifs(notes, grid, beats, peaks, triplets=()):
    """Return revised onsets, supported triplet beats, and a recurrence audit."""
    beat_map = {beat.position: beat for beat in beats}
    times = [time for time, _ in peaks]
    strengths = dict(peaks)
    line = upper_attacks(notes, grid, peaks)
    comparisons = set()
    pitch_variations = set()
    suggestions = defaultdict(set)
    for left, right in matched_motifs(line):
        interval = right[0].pitch - left[0].pitch
        if right[2].pitch - left[2].pitch != interval:
            pitch_variations.add((left[2], right[2], interval))
            continue
        comparisons.update(zip(left, right))
        for i in range(1, len(left) - 1):
            a, b = left[i], right[i]
            if min(strengths[a.time], strengths[b.time]) < .85:
                continue
            first = bracketed_third(left[i - 1:i + 2], beat_map)
            second = bracketed_third(right[i - 1:i + 2], beat_map)
            if first is None or second is None or first[1] != second[1]:
                continue
            if abs(first[2] - second[2]) > MAX_PHASE_DIFFERENCE:
                continue
            at_a = supported_slot(a, *first[:2], notes, times)
            at_b = supported_slot(b, *second[:2], notes, times)
            if at_a is None or at_b is None:
                continue
            suggestions[a].add((first[0].position, at_a, b.time))
            suggestions[b].add((second[0].position, at_b, a.time))

    lanes = defaultdict(list)
    for i, note in enumerate(notes):
        lanes[note["stem"], note["midi"]].append(i)
    previous_end, next_start = {}, {}
    for lane in lanes.values():
        lane.sort(key=lambda i: notes[i]["start"])
        for previous, current in zip(lane, lane[1:]):
            previous_end[current] = notes[previous]["end"]
            next_start[previous] = notes[current]["start"]
    by_target = defaultdict(list)
    for event, votes in suggestions.items():
        locations = {(beat, target) for beat, target, _ in votes}
        if len(locations) == 1:
            beat, target = next(iter(locations))
            by_target[beat, target].append(event)

    revised, changes, supported = list(notes), [], set()
    for (beat, target), events in sorted(by_target.items()):
        if len(events) != 1:
            continue
        event, = events
        if any(not previous_end.get(i, 0) <= target <= notes[i]["end"] - .025
               or target >= next_start.get(i, float("inf")) for i in event.members):
            continue
        supported.add(beat)
        other = sorted({time for _, _, time in suggestions[event]})
        for i in event.members:
            note = notes[i]
            if abs(note["start"] - target) >= MIN_MOTIF_MOVE:
                revised[i] = {**note, "start": target}
                changes.append({"stem": note["stem"], "midi": note["midi"], "note_start": note["start"],
                                "field": "start", "from": note["start"], "to": target,
                                "acoustic_attack": event.time, "motif_attacks": other})

    before = set(triplets) | grid.triplet_beats(notes)
    after = set(triplets) | supported | grid.triplet_beats(revised)
    issues = []
    onset_differences_before = onset_differences = 0
    for a, b in sorted(comparisons):
        original = [grid.quant(notes[e.note]["start"], before) for e in (a, b)]
        starts = [grid.quant(revised[e.note]["start"], after) for e in (a, b)]
        mismatch_before = original[0] % 1 != original[1] % 1
        mismatch = starts[0] % 1 != starts[1] % 1
        onset_differences_before += mismatch_before
        onset_differences += mismatch
        lengths = [grid.time_to_pos(notes[e.note]["end"]) - grid.time_to_pos(notes[e.note]["start"])
                   for e in (a, b)]
        if mismatch_before or mismatch or abs(lengths[0] - lengths[1]) > .25:
            issues.append({"times": [a.time, b.time], "pitches": [a.pitch, b.pitch],
                           "acoustic_phases": [round(e.position % 1, 4) for e in (a, b)],
                           "grid_phases_before": [str(q % 1) for q in original],
                           "grid_phases": [str(q % 1) for q in starts],
                           "source_lengths_q": [round(q, 4) for q in lengths],
                           "release_difference": abs(lengths[0] - lengths[1]) > .25})
    report = {"matched_attack_pairs": len(comparisons),
              "onset_differences_before": onset_differences_before,
              "onset_differences": onset_differences, "differences": issues,
              "pitch_variations": [{"times": [a.time, b.time], "pitches": [a.pitch, b.pitch],
                                    "expected_transposition": interval}
                                   for a, b, interval in sorted(pitch_variations)]}
    return revised, supported, changes, report
