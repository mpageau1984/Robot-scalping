"""Indicateurs techniques incrémentaux (une mise à jour par bougie, sans dépendances)."""
from collections import deque
import math


class EMA:
    """Moyenne mobile exponentielle."""
    __slots__ = ("n", "k", "v", "count")

    def __init__(self, n):
        self.n = n
        self.k = 2.0 / (n + 1)
        self.v = None
        self.count = 0

    def update(self, x):
        self.v = x if self.v is None else self.v + self.k * (x - self.v)
        self.count += 1
        return self.v

    @property
    def ready(self):
        return self.count >= self.n


class ATR:
    """Average True Range (lissage de Wilder)."""
    __slots__ = ("n", "v", "pc", "count", "_sum")

    def __init__(self, n):
        self.n = n
        self.v = None
        self.pc = None
        self.count = 0
        self._sum = 0.0

    def update(self, h, l, c):
        tr = h - l if self.pc is None else max(h - l, abs(h - self.pc), abs(l - self.pc))
        self.pc = c
        self.count += 1
        if self.count <= self.n:
            self._sum += tr
            self.v = self._sum / self.count
        else:
            self.v = (self.v * (self.n - 1) + tr) / self.n
        return self.v

    @property
    def ready(self):
        return self.count >= self.n


class RSI:
    """Relative Strength Index (lissage de Wilder)."""
    __slots__ = ("n", "pc", "ag", "al", "count", "v")

    def __init__(self, n):
        self.n = n
        self.pc = None
        self.ag = 0.0
        self.al = 0.0
        self.count = 0
        self.v = None

    def update(self, c):
        if self.pc is None:
            self.pc = c
            return None
        ch = c - self.pc
        self.pc = c
        g = ch if ch > 0 else 0.0
        l = -ch if ch < 0 else 0.0
        self.count += 1
        if self.count <= self.n:
            self.ag += (g - self.ag) / self.count
            self.al += (l - self.al) / self.count
        else:
            self.ag = (self.ag * (self.n - 1) + g) / self.n
            self.al = (self.al * (self.n - 1) + l) / self.n
        if self.count >= self.n:
            self.v = 100.0 if self.al == 0 else 100.0 - 100.0 / (1.0 + self.ag / self.al)
        return self.v


class Window:
    """Fenêtre glissante : moyenne, écart-type, max, min."""
    __slots__ = ("n", "q")

    def __init__(self, n):
        self.n = n
        self.q = deque(maxlen=n)

    def push(self, x):
        self.q.append(x)

    @property
    def full(self):
        return len(self.q) == self.n

    def mean(self):
        return sum(self.q) / len(self.q)

    def std(self):
        m = self.mean()
        return math.sqrt(sum((x - m) * (x - m) for x in self.q) / len(self.q))

    def max(self):
        return max(self.q)

    def min(self):
        return min(self.q)


class BarAggregator:
    """Regroupe des bougies 1 minute en barres de `tf_sec` secondes (alignées sur l'heure UTC).

    Une barre est émise dès que sa dernière minute arrive ; si cette minute manque
    (aucune transaction), elle est émise à l'arrivée de la bougie suivante.
    """
    __slots__ = ("tf", "cur")

    def __init__(self, tf_sec):
        self.tf = tf_sec
        self.cur = None

    def update(self, ts, o, h, l, c, v):
        out = []
        b = ts - ts % self.tf
        cur = self.cur
        if cur is not None and cur[0] != b:
            out.append(tuple(cur))
            cur = None
        if cur is None:
            cur = [b, o, h, l, c, v]
        else:
            if h > cur[2]:
                cur[2] = h
            if l < cur[3]:
                cur[3] = l
            cur[4] = c
            cur[5] += v
        if (ts + 60) % self.tf == 0:
            out.append(tuple(cur))
            cur = None
        self.cur = cur
        return out
