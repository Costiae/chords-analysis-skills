"""Convert recording times in seconds to notated quarter-note positions."""

from bisect import bisect_left, bisect_right
from itertools import accumulate
from statistics import median

QUANT = 4  # subdivisions per quarter note


class Grid:
    def __init__(self, downbeats, meter, end_time, bpm=None, meter_map=None,
                 beats=None, leading_bars=0):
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
        recent = [b - a for a, b in zip(self.db, self.db[1:])
                  if b > a and signature_at(a) == self.tail_signature]
        if recent:
            self.tail_seconds = median(recent[-4:])
        if not self.db:
            self.db = [0.]
        while len(self.db) < 2 or self.db[-1] < end_time:
            self.db.append(self.db[-1] + self.tail_seconds)
        self.signatures = [signature_at(t) for t in self.db[:-1]]
        self.positions = [0.] + list(accumulate(n * 4 / d for n, d in self.signatures))

        self._beat_boundaries = {}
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
                self._beat_boundaries[k] = boundaries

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
        """Return time anchors and the notated quarter length between anchors."""
        if k in self._beat_boundaries:
            return self._beat_boundaries[k], 1.0
        return self.db[k:k + 2], self.bar_quarters(k)

    def ensure_position(self, position):
        """Cover a note whose quantized release falls past the final bar."""
        n, d = self.tail_signature
        while self.positions[-1] < position:
            self.db.append(self.db[-1] + self.tail_seconds)
            self.signatures.append(self.tail_signature)
            self.positions.append(self.positions[-1] + n * 4 / d)

    def time_to_pos(self, t):
        if t < self.db[0] - 1e-6:
            return None
        k = bisect_right(self.db, t) - 1
        k = max(0, min(k, self.bars - 1))
        times, step = self.timing(k)
        i = max(0, min(bisect_right(times, t) - 1, len(times) - 2))
        frac = (t - times[i]) / max(times[i + 1] - times[i], 1e-6)
        return self.positions[k] + (i + frac) * step

    def quant(self, t):
        pos = self.time_to_pos(t)
        if pos is None:
            return None
        return round(pos * QUANT) / QUANT

    def bar_of(self, pos):
        return max(0, min(bisect_right(self.positions, pos + 1e-9) - 1, self.bars - 1))


def printed_tempos(grid, bar_count):
    """Summarize the opening pulse and sustained changes for the printed score."""
    measured = [k for k in grid.measured_bars if k < bar_count] or [0]
    rates = [60 * grid.bar_quarters(k) / grid.bar_len(k) for k in measured]
    window = 6
    reference = median(rates[:window])
    labels = {0: max(1, round(reference / 5) * 5)}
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
        labels[measured[i]] = max(1, round(reference / 5) * 5)
        next_change = i + window
    return labels


def tempo_marks(grid, bar_count):
    """Yield per-measure tempo marks with separate print and playback values."""
    from music21.tempo import MetronomeMark

    printed = printed_tempos(grid, bar_count)
    previous = None
    for k in range(bar_count):
        times, step = grid.timing(k)
        marks = []
        for i, (start, end) in enumerate(zip(times, times[1:])):
            bpm = round(60 * step / (end - start), 6)
            label = printed.get(k) if i == 0 else None
            if bpm != previous or label is not None:
                mark = MetronomeMark(number=bpm if label is None else label)
                mark.numberImplicit = label is None
                mark.numberSounding = bpm
                marks.append((i * step, mark))
                previous = bpm
        yield marks
