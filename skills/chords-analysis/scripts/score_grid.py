"""Convert recording times in seconds to notated quarter-note positions."""

from bisect import bisect_right

QUANT = 4  # subdivisions per quarter note


class Grid:
    def __init__(self, downbeats, meter, end_time, bpm=None):
        self.db = [float(x) for x in downbeats if x is not None]
        self.meter = int(meter or 4)
        if not self.db:
            bar = 4 * 60.0 / max(float(bpm or 120.0), 1e-6)
            n = int(end_time // bar) + 2
            self.db = [i * bar for i in range(n)]
        if len(self.db) >= 2:
            tail = sorted(b - a for a, b in zip(self.db, self.db[1:]))
            bar = tail[len(tail) // 2]
        else:
            bar = 4 * 60.0 / max(float(bpm or 120.0), 1e-6)
        while self.db[-1] < end_time:
            self.db.append(self.db[-1] + bar)

    @property
    def start(self):
        return self.db[0]

    @property
    def bars(self):
        return len(self.db) - 1

    def bar_len(self, k):
        return self.db[k + 1] - self.db[k]

    def time_to_pos(self, t):
        if t < self.db[0] - 1e-6:
            return None
        k = bisect_right(self.db, t) - 1
        k = max(0, min(k, self.bars - 1))
        frac = (t - self.db[k]) / max(self.bar_len(k), 1e-6)
        return k * self.meter + frac * self.meter

    def quant(self, t):
        pos = self.time_to_pos(t)
        if pos is None:
            return None
        return round(pos * QUANT) / QUANT

    def bar_of(self, pos):
        return max(0, min(int(pos // self.meter + 1e-9), self.bars - 1))
