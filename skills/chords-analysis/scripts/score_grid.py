"""Convert recording times in seconds to notated quarter-note positions."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from fractions import Fraction
from itertools import accumulate
from math import ceil, floor, isfinite
from statistics import median

QUANT = 4  # subdivisions per quarter note
NOTE_TICKS = 48  # common grid, including finer percussion subdivisions for rapid retriggers
PIANO_HAND_SPLIT = 60  # Middle C belongs to the upper staff.


class Grid:
    def __init__(self, downbeats, meter, end_time, bpm=None, meter_map=None,
                 beats=None, leading_bars=0, pickup=None, reviewed_triplet_beats=()):
        times_in = downbeats if isinstance(downbeats, (list, tuple)) else ()
        self.db = [float(x) for x in times_in if x is not None]
        self.measured_bars = range(leading_bars, len(self.db) - 1)
        self.meter = int(meter or 4)
        changes = meter_map or []
        times = [c["time"] for c in changes]

        def signature_at(t):
            if not changes:
                return self.meter, 4
            item = changes[max(0, bisect_right(times, t + 1e-6) - 1)]
            return item["numerator"], item["denominator"]

        self.tail_signature = signature_at(self.db[-1] if self.db else 0)
        n, d = self.tail_signature
        self.tail_seconds = n * 4 / d * 60 / max(float(bpm or 120.0), 1e-6)
        measured = self.db[leading_bars:] if pickup else self.db
        recent = [b - a for a, b in zip(measured, measured[1:])
                  if b > a and signature_at(a) == self.tail_signature]
        if recent:
            self.tail_seconds = median(recent[-4:])
        if not self.db:
            self.db = [0.]
        while len(self.db) < 2 or self.db[-1] < end_time:
            self.db.append(self.db[-1] + self.tail_seconds)
        self.signatures = [signature_at(t) for t in self.db[:-1]]
        self.positions = [0] + list(accumulate(Fraction(n * 4, d) for n, d in self.signatures))
        self.pickup_padding = 0
        self.reviewed_triplets = set()

        self._beat_anchors = {}
        if pickup:
            length = Fraction(str(pickup["quarter_length"]))
            if not 0 < length < self.positions[1] or length.denominator not in (1, 2, 3, 4):
                raise ValueError("Pickup length must fit within the first meter on the supported note grid")
            self.pickup_padding = self.positions[1] - length
            self.positions[0] = self.pickup_padding
            if length.denominator == 3:
                self.reviewed_triplets.update(range(floor(self.positions[0]), ceil(self.positions[1])))
            pulses = [float(t) for t in pickup.get("beats", ())]
            if pulses:
                positions = list(range(floor(self.positions[0]) + 1, ceil(self.positions[1])))
                times = [self.db[0], *pulses, self.db[1]]
                if (len(pulses) != len(positions) or any(not isfinite(t) for t in times)
                        or any(b <= a for a, b in zip(times, times[1:]))):
                    raise ValueError("Pickup beats must locate each quarter boundary before the first downbeat")
                self._beat_anchors[0] = (times, [self.positions[0], *positions, self.positions[1]])
        pulses = sorted({float(t) for t in (beats or []) if t is not None})
        for k in self.measured_bars:
            n, d = self.signatures[k]
            if d != 4 or not pulses:
                continue
            start, end = self.db[k:k + 2]
            detected = pulses[bisect_left(pulses, start - 1e-6):bisect_right(pulses, end + 1e-6)]
            if (len(detected) != n + 1 or abs(detected[0] - start) > 1e-6
                    or abs(detected[-1] - end) > 1e-6):
                continue
            boundaries = [start, *detected[1:-1], end]
            period = (end - start) / n
            # A missing pulse or a manual barline can make the beat count unreliable.
            if all(0.5 * period <= b - a <= 1.5 * period
                   for a, b in zip(boundaries, boundaries[1:])):
                self._beat_anchors[k] = (boundaries, [self.positions[k] + i for i in range(n + 1)])
        for time in reviewed_triplet_beats:
            pos = self.time_to_pos(float(time))
            if (pos is None or not isfinite(pos) or abs(pos - round(pos)) > 1e-6
                    or pos >= self.positions[-1] or self.signatures[self.bar_of(pos)][1] != 4):
                raise ValueError("A reviewed triplet beat must start on a quarter-note beat")
            self.reviewed_triplets.add(round(pos))

    @property
    def start(self):
        return self.db[0]

    @property
    def bars(self):
        return len(self.db) - 1

    def bar_len(self, k):
        return self.db[k + 1] - self.db[k]

    def bar_quarters(self, k):
        return self.positions[k + 1] - self.positions[k]

    def timing(self, k):
        """Return paired recording times and metrical quarter positions."""
        return self._beat_anchors.get(k, (self.db[k:k + 2], self.positions[k:k + 2]))

    def recording_timeline(self, bar_count):
        """Map engraved quarter-note positions to the recording's beat times."""
        points = []
        for bar in range(bar_count):
            times, positions = self.timing(bar)
            points.extend([float(q - self.pickup_padding), t] for q, t in zip(positions[:-1], times))
        points.append([float(self.positions[bar_count] - self.pickup_padding), self.db[bar_count]])
        return points

    def ensure_position(self, position):
        """Cover a note whose quantized release falls past the final bar."""
        n, d = self.tail_signature
        while self.positions[-1] < position:
            self.db.append(self.db[-1] + self.tail_seconds)
            self.signatures.append(self.tail_signature)
            self.positions.append(self.positions[-1] + Fraction(n * 4, d))

    def time_to_pos(self, t):
        if t < self.db[0] - 1e-6:
            return None
        k = bisect_right(self.db, t) - 1
        k = max(0, min(k, self.bars - 1))
        times, positions = self.timing(k)
        i = max(0, min(bisect_right(times, t) - 1, len(times) - 2))
        frac = (t - times[i]) / max(times[i + 1] - times[i], 1e-6)
        return positions[i] + frac * (positions[i + 1] - positions[i])

    def quant(self, t, triplets=()):
        pos = self.time_to_pos(t)
        if pos is None:
            return None
        beat = floor(pos)
        divisions = self.subdivisions(beat, triplets)
        return max(self.positions[0], Fraction(round(pos * divisions), divisions))

    def subdivisions(self, beat, triplets=()):
        return 3 if beat in self.reviewed_triplets or beat in triplets else QUANT

    def note_span(self, start, end, triplets):
        left = self.quant(start, triplets)
        right = self.quant(end, triplets)
        if left is None or right is None:
            return None
        step = Fraction(1, self.subdivisions(floor(left), triplets))
        return left, max(left + step, right)

    def triplet_beats(self, notes):
        """Require attacks near both internal thirds of the same quarter beat."""
        offsets = defaultdict(list)
        for note in notes:
            if note.get("velocity", 1) < 0.38:
                continue
            pos = self.time_to_pos(note["start"])
            if pos is None or self.signatures[self.bar_of(pos)][1] != 4:
                continue
            beat = floor(pos)
            offsets[beat].append(pos - beat)
        return {beat for beat, phases in offsets.items()
                if all(any(abs(phase - slot) <= 0.05 for phase in phases) for slot in (1 / 3, 2 / 3))
                and not any(min(abs(phase - slot) for slot in (0.25, 0.5, 0.75)) <= 0.035
                            for phase in phases)}

    def triplets_in_bar(self, bar, triplets):
        start, end = self.positions[bar:bar + 2]
        return [beat - start for beat in sorted(self.reviewed_triplets.union(triplets))
                if beat < end and beat + 1 > start]

    def bar_of(self, pos):
        return max(0, min(bisect_right(self.positions, pos + 1e-9) - 1, self.bars - 1))


def tempo_region_starts(grid, bar_count):
    """Find barlines where the following bars support a sustained tempo change."""
    measured = [k for k in grid.measured_bars if k < bar_count] or [0]
    rates = [60 * grid.bar_quarters(k) / grid.bar_len(k) for k in measured]
    window = 6
    reference = median(rates[:window])
    starts = [0]
    next_change = window
    for i in range(window, len(rates) - window + 1):
        if i < next_change:
            continue
        span = rates[i:i + window]
        lower, upper = reference * 0.92, reference * 1.08
        if span[0] <= lower:
            supporting = sum(rate <= lower for rate in span)
        elif span[0] >= upper:
            supporting = sum(rate >= upper for rate in span)
        else:
            continue
        if supporting < window - 1:
            continue
        reference = median(span)
        starts.append(measured[i])
        next_change = i + window
    return starts


def tempo_plan(grid, bar_count):
    """Fit one constant playback tempo between consecutive region boundaries."""
    boundaries = [*tempo_region_starts(grid, bar_count), bar_count]
    for start, end in zip(boundaries, boundaries[1:]):
        # Appended tail bars can differ between exports of the same recording.
        observed_end = min(end, grid.measured_bars.stop)
        fit_end = observed_end if observed_end > start else end
        quarters = grid.positions[fit_end] - grid.positions[start]
        seconds = grid.db[fit_end] - grid.db[start]
        yield start, round(60 * quarters / seconds, 6)


def playback_tempos(grid, bar_count):
    """Fit shared beat anchors within 40 ms, then export one tempo per segment."""
    points = grid.recording_timeline(bar_count)
    anchors = {0, len(points) - 1}
    pending = [(0, len(points) - 1)]
    while pending:
        start, end = pending.pop()
        if end - start == 1:
            continue
        q0, t0 = points[start]
        q1, t1 = points[end]
        seconds_per_quarter = (t1 - t0) / (q1 - q0)
        error, anchor = max((abs(time - (t0 + (quarter - q0) * seconds_per_quarter)), i)
                            for i, (quarter, time) in enumerate(points[start + 1:end], start + 1))
        if error > .04:
            anchors.add(anchor)
            pending.extend(((start, anchor), (anchor, end)))
    kept = [points[i] for i in sorted(anchors)]
    return [(q0, round(1_000_000 * (t1 - t0) / (q1 - q0)))
            for (q0, t0), (q1, t1) in zip(kept, kept[1:])]


def tempo_marks(grid, bar_count):
    from music21.tempo import MetronomeMark

    marks = [[] for _ in range(bar_count)]
    for start, bpm in tempo_plan(grid, bar_count):
        mark = MetronomeMark(number=max(1, round(bpm)))
        mark.numberSounding = bpm
        marks[start].append((0, mark))
    return marks


def insert_tied_duration(container, offset, item, incoming=False, outgoing=False, triplet_offsets=()):
    from copy import deepcopy
    from music21.duration import Duration, Tuplet
    from music21.tie import Tie

    end = offset + item.quarterLength
    cuts = {offset, end}
    for beat in triplet_offsets:
        if beat < offset < beat + 1 or beat < end < beat + 1:
            cuts.update(at for at in (beat, beat + 1) if offset < at < end)
    if len(cuts) == 2:
        pieces = item.splitAtDurations()
    else:
        pieces = []
        boundaries = sorted(cuts)
        for left, right in zip(boundaries, boundaries[1:]):
            segment = deepcopy(item)
            segment.quarterLength = right - left
            pieces.extend(segment.splitAtDurations())
    for index, piece in enumerate(pieces):
        if piece.quarterLength == Fraction(2, 3):
            duration = Duration("quarter")
            duration.appendTuplet(Tuplet(3, 2, "eighth"))
            piece.duration = duration
        if not piece.isRest:
            original_heads = item.notes if item.isChord else (item,)
            heads = piece.notes if piece.isChord else (piece,)
            for original, head in zip(original_heads, heads):
                original_tie = original.tie.type if original.tie else None
                ties_in = incoming or index > 0 or original_tie in ("stop", "continue")
                ties_out = outgoing or index < len(pieces) - 1 or original_tie in ("start", "continue")
                if ties_in or ties_out:
                    mode = ("continue" if ties_out else "stop") if ties_in else "start"
                    head.tie = Tie(mode)
        container.insert(offset, piece)
        offset += piece.quarterLength
