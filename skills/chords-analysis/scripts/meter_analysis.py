"""Keep the model's bar counts, and accept explicit meter changes by bar."""

from bisect import bisect_left
from collections import Counter
from itertools import groupby
from math import isfinite, log


def mixed_downbeats(beats, downbeats, activations, fps):
    """Offer a mixed-meter decode when it beats both constant-meter paths.

    allin1's default Viterbi decode chooses one meter for the entire track.
    Here the same model's downbeat activations are scored on its beat times.
    A switch needs two complete bars on either side and a clear downbeat.
    """
    if not downbeats or fps is None or fps <= 0 or len(beats) < 13:
        return None
    first = bisect_left(beats, downbeats[0])
    if first == len(beats) or beats[first] != downbeats[0]:
        return None
    radius = max(1, round(fps * .04))

    def evidence(time):
        center = round(time * fps)
        lo, hi = max(0, center - radius), min(len(activations["downbeat"]), center + radius + 1)
        if lo >= hi:
            return .05
        down = max(activations["downbeat"][lo:hi])
        beat = max(activations["beat"][lo:hi])
        return max(.05, min(.95, float(down) / max(.1, float(beat))))

    probabilities = [evidence(t) for t in beats]
    weights = [log(p / (1 - p)) for p in probabilities]
    # Each state is (last meter, consecutive complete bars capped at two).
    # Backpointers keep time and space linear in the number of beats.
    rows = [{} for _ in beats]
    rows[first][(0, 0)] = (0., None)
    switch_cost = 2.
    for i in range(first, len(beats)):
        for (previous, count), (score, _) in rows[i].items():
            for n in (3, 4):
                j = i + n
                if j >= len(beats):
                    continue
                change = previous not in (0, n)
                if change and (count < 2 or probabilities[i] < .55):
                    continue
                state = (n, min(2, count + 1) if n == previous else 1)
                value = score + weights[j] - (switch_cost if change else 0.)
                if state not in rows[j] or value > rows[j][state][0]:
                    rows[j][state] = (value, (i, (previous, count)))

    terminals = [(score, i, state) for i in range(max(first, len(beats) - 4), len(beats))
                 for state, (score, _) in rows[i].items()
                 if state[1] == 2 and len(beats) - 1 - i < state[0]]
    if not terminals:
        return None
    score, i, state = max(terminals)
    constant = max(sum(weights[first + n::n]) for n in (3, 4))
    if score < constant + 2.:
        return None

    boundaries = [i]
    while i != first:
        i, state = rows[i][state][1]
        boundaries.append(i)
    boundaries.reverse()
    lengths = [b - a for a, b in zip(boundaries, boundaries[1:])]
    if len(set(lengths)) < 2:
        return None
    positions = [0] * len(beats)
    # Before the first downbeat there may be pickup beats, left unassigned.
    for i, j in zip(boundaries, boundaries[1:] + [len(beats)]):
        positions[i:j] = range(1, j - i + 1)
    return [beats[i] for i in boundaries], positions, round(score - constant, 3)


def inferred_meter(beats, downbeats, beat_positions=None):
    """Report sustained 3/4 and 4/4 runs, keeping isolated bars for review."""
    if len(downbeats) < 2 or not beats:
        return [], []
    # allin1 emits beat and downbeat times from the same decode. A tolerance
    # permits rounded or hand-edited inputs without treating a nearby beat
    # from another measure as this downbeat.
    def index_at(time):
        i = bisect_left(beats, time)
        candidates = [j for j in (i - 1, i) if 0 <= j < len(beats)]
        nearest = min(candidates, key=lambda j: abs(beats[j] - time))
        return nearest if abs(beats[nearest] - time) <= 0.03 else None

    indices = [index_at(t) for t in downbeats]
    has_positions = beat_positions is not None and len(beat_positions) == len(beats)
    counts = []
    for i, j in zip(indices, indices[1:]):
        count = j - i if i is not None and j is not None and j > i else None
        if count is not None and has_positions:
            if beat_positions[i:j] != list(range(1, count + 1)) or beat_positions[j] != 1:
                count = None
        counts.append(count)

    runs = [(count, len(list(group))) for count, group in groupby(counts)]
    stable = Counter(count for count in counts if count in (3, 4))
    if not stable:
        return [], [
            {"bar": i + 1, "time": downbeats[i], "observed_beats": count}
            for i, count in enumerate(counts)
        ]
    changes, review = [], []
    # Use the earliest sustained run as the starting meter. In a very short
    # recording, fall back to the most common supported count.
    active = next((n for n, length in runs if n in (3, 4) and length >= 2),
                  stable.most_common(1)[0][0])
    initial = active
    bar = 1
    for count, length in runs:
        if count in (3, 4) and count != active and length >= 2:
            changes.append({"bar": bar, "time": downbeats[bar - 1],
                            "numerator": count, "denominator": 4,
                            "source": "beat_tracking", "bars_observed": length})
            active = count
        elif count != active:
            review.extend({"bar": b, "time": downbeats[b - 1], "observed_beats": count}
                          for b in range(bar, bar + length))
        bar += length
    changes.insert(0, {"bar": 1, "time": downbeats[0], "numerator": initial, "denominator": 4,
                       "source": "beat_tracking", "bars_observed": runs[0][1]
                       if runs[0][0] == initial else 0})
    return changes, review


def explicit_meter(changes, downbeats):
    """Bind a manual meter list to the detected downbeat timeline."""
    if not isinstance(changes, list) or not changes:
        raise ValueError("Expected a nonempty meter map list")
    result = []
    last = 0
    for entry in changes:
        if not isinstance(entry, dict):
            raise ValueError("Meter changes must be objects")
        bar, numerator, denominator = (entry.get(k) for k in ("bar", "numerator", "denominator"))
        if (type(bar) is not int or not last < bar <= len(downbeats)
                or (not result and bar != 1)):
            raise ValueError("Meter changes must start at bar 1 and use increasing detected bar numbers")
        if (type(numerator) is not int or not 1 <= numerator <= 32
                or type(denominator) is not int or denominator not in (2, 4, 8, 16)):
            raise ValueError("Expected numerator 1–32 and denominator 2, 4, 8, or 16")
        if result and (numerator, denominator) == (
                result[-1]["numerator"], result[-1]["denominator"]):
            raise ValueError(f"Repeated meter at bar {bar}")
        result.append({"bar": bar, "time": downbeats[bar - 1], "numerator": numerator,
                       "denominator": denominator, "source": "manual"})
        last = bar
    return result


def apply_manual_meter(structure, document):
    """A manual file may also replace the downbeats when barlines are known."""
    changes = document.get("changes") if isinstance(document, dict) else document
    downbeats = (document.get("downbeats", structure["downbeats"])
                 if isinstance(document, dict) else structure["downbeats"])
    if (not isinstance(downbeats, list)
            or any(type(t) not in (int, float) or not isfinite(t) or t < 0 for t in downbeats)
            or any(b <= a for a, b in zip(downbeats, downbeats[1:]))):
        raise ValueError("Manual downbeats must be nonnegative and strictly increasing")
    timeline = explicit_meter(changes, downbeats)
    structure.update(downbeats=downbeats, meter_map=timeline,
                     meter=timeline[0]["numerator"], meter_review=[])
    structure.pop("mixed_meter_evidence_gain", None)
    structure.pop("beat_positions", None)
