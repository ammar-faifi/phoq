"""What a part does at random, fixed for all lab time.

Every part has a :class:`History`, ``part.history``. Its numbers are computed from the
bench's seed, the part's name, what they are for, and a lab time or the number of an
event. Nothing is stored. So whoever looks at a moment sees the same there, however
often and in whatever order, and :meth:`phoq.Setup.rewind` brings it back.
"""

from __future__ import annotations

import math
from fractions import Fraction
from hashlib import blake2b

import numpy as np
from scipy.special import ndtri

from .labtime import LabTimes

SPAN = 31
"""A random walk starts at 0 and is back there after 2^31 s, 68 years."""

BEFORE = Fraction(2**SPAN, 3)
"""How much of that lies before lab time 0 [s]. At a third of it no round lab time is the
border of a long interval, where a look would take longer."""

FINEST = 50
"""Every look at a random walk goes down to intervals of 2^-50 s, about 1 fs, whatever it
asks for. So the walk depends on the lab time alone, not on who looks. Times closer
together than that count as one. (Intervals are numbered modulo 2^64, so what a walk does
within 1 ps repeats after 194 days of lab time, and within 1 fs after 4.5 hours.)"""

PIECE = 2**16
"""How many moments a random walk is worked out for at once, which fit the processor's
cache."""

CELLS = 2**15
"""How many equal parts the table of normal numbers divides 0 to 1 into."""

QUANTILES = ndtri(np.arange(CELLS + 1) / CELLS).clip(-9.0, 9.0)
"""The normal numbers that belong to the borders of these parts."""


class History:
    """The random numbers of one part. Each kind has a name, ``what``, and two kinds
    have nothing to do with each other."""

    def __init__(self, seed, name: str | None):
        self.seed = seed
        """The bench's ``history_seed``."""

        self.name = name
        """The part's name."""

    def _key(self, what: str) -> int:
        """Where the numbers of the kind ``what`` begin."""
        told = f"{self.seed}/{self.name}/{what}".encode()
        return int.from_bytes(blake2b(told, digest_size=8).digest(), "little")

    # ---- events ----------------------------------------------------------------------
    def uniform(self, what: str, k=0, start: int = 0):
        """A random number between 0 and 1 for event ``start + k``, such as a pulse's
        phase. ``k`` is a whole number or an array of them."""
        x = _uniform(self._key(what) + start, np.atleast_1d(k))
        return x.reshape(np.shape(k))[()]

    def normal(self, what: str, k=0, start: int = 0):
        """A normal random number of variance 1 for event ``start + k``, such as an
        edge's time error."""
        x = _normal(self._key(what) + start, np.atleast_1d(k))
        return x.reshape(np.shape(k))[()]

    # ---- time ------------------------------------------------------------------------
    def walk(self, what: str, t) -> np.ndarray:
        """Where a random walk is at the lab times ``t`` [s], which may have a row for
        each path of the light. From one time to another it goes a normal distance,
        whose variance is the time between them."""
        return _walk(self._key(what), LabTimes.of(t))

    def white(self, what: str, t, dt) -> np.ndarray:
        """White noise averaged over the bins from ``t`` to ``t + dt`` [s]: how far a
        random walk gets in each, divided by ``dt``. Its variance is 1/``dt``, which is
        a two-sided PSD of 1 per Hz."""
        t = LabTimes.of(t)
        ends = t.after + dt
        gaps = np.abs(ends[..., :-1] - t.after[..., 1:]) if t.ndim else np.inf
        if np.max(gaps, initial=0.0) < 2.0**-FINEST:
            # bins that follow one another share their edges, which halves the work
            edges = np.append(t.after, ends[..., -1:], axis=-1)
            return np.diff(self.walk(what, LabTimes(t.start, edges))) / dt
        began, ended = self.walk(what, LabTimes(t.start, np.stack((t.after, ends))))
        return (ended - began) / dt


# ---- events --------------------------------------------------------------------------
def _hash(key: int, k: np.ndarray) -> np.ndarray:
    """64 random bits for each whole number ``key + k`` (splitmix64)."""
    z = (k.astype(np.uint64) + np.uint64(key % 2**64)) * np.uint64(0x9E3779B97F4A7C15)
    z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
    z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    return z ^ (z >> np.uint64(31))


def _uniform(key: int, k: np.ndarray) -> np.ndarray:
    return ((_hash(key, k) >> np.uint64(11)).astype(np.float64) + 0.5) / 2.0**53


def _normal(key: int, k: np.ndarray) -> np.ndarray:
    """A normal number of variance 1 for each whole number ``key + k``.

    The table is not necessary: ``ndtri(u)`` gives the same numbers to a millionth. It
    only saves time, since a walk takes some 20 of them for each moment."""
    u = _uniform(key, k)
    x = u * CELLS
    i = x.astype(np.int64)
    z = QUANTILES[i]
    z += (x - i) * (QUANTILES[i + 1] - z)
    rare = np.abs(z) > 2.4  # the table is too coarse for these
    z[rare] = ndtri(u[rare])
    return z


# ---- the walk ------------------------------------------------------------------------
# Halved k times, the span is 2^k intervals of 2^(SPAN - k) s, numbered from 0. In the
# middle of each the walk is at the mean of both ends plus a random number that belongs
# to that interval. So any moment can be reached from the ends of the span.
def _walk(key: int, t: LabTimes) -> np.ndarray:
    """The walk at the times ``t``, a row of them for each path."""
    if not t.size:
        return np.zeros(t.shape)
    rows = t.after.reshape(-1, t.shape[-1] if t.ndim else 1)
    if np.diff(rows).min(initial=0.0) < 0:  # in no order
        order = np.argsort(rows)
        in_order = LabTimes(t.start, np.take_along_axis(rows, order, axis=1))
        out = np.empty(rows.shape)
        np.put_along_axis(out, order, _walk(key, in_order), axis=1)
        return out.reshape(t.shape)
    keys = [int(x) for x in _hash(key, np.arange(SPAN + FINEST + 1))]
    # first a grid with about one point for each time, then each time by itself
    n = rows.shape[1]
    k = _halvings((rows[0, -1] - rows[0, 0]) / max(n - 1, 1))
    place = (t.start + BEFORE) * Fraction(2) ** (k - SPAN)
    whole = math.floor(place)
    place = float(place - whole) + np.ldexp(rows, k - SPAN)
    out = np.empty(rows.shape)
    # Not necessary, only 2 to 6 times as fast: paths whose times overlap share a grid
    # and go through the halvings together, and long rows do so in pieces.
    overlap = np.ptp(rows[:, 0]) <= rows[0, -1] - rows[0, 0]
    together = [slice(None)] if overlap else range(len(rows))
    step = max(1, PIECE // len(rows)) if overlap else PIECE
    for part in [(r, slice(a, a + step)) for r in together for a in range(0, n, step)]:
        x = place[part]
        i = np.floor(x)
        x = x - i  # how far into its interval each time is
        lowest = i.min()
        first, i = whole + int(lowest), (i - lowest).astype(np.int64)
        grid = _grid(keys, first, first + int(i.max()) + 1, k)
        w = grid[i]
        w += x * (grid[i + 1] - w)
        for level in range(k, SPAN + FINEST):
            # the middle moves, and all around it in proportion
            size = 2.0 ** ((SPAN - level) / 2) * np.minimum(x, 1 - x)
            w += size * _normal(first + keys[level], i)
            x = 2 * x
            later = x >= 1
            x, first, i = x - later, 2 * first, 2 * i + later
        # inside the finest interval: what a walk does between two known ends
        size = np.sqrt(x * (1 - x) * 2.0**-FINEST)
        out[part] = w + size * _normal(first + keys[-1], i)
    return out.reshape(t.shape)


def _halvings(width: float) -> int:
    """How often to halve the span until its intervals are no longer than ``width`` [s].
    Rounding of ``width`` never asks for one more."""
    return max(0, SPAN - math.floor(math.log2(max(width, 2.0**-FINEST)) + 1e-6))


def _grid(keys: list[int], lo: int, hi: int, k: int) -> np.ndarray:
    """The walk at the borders ``lo`` to ``hi`` of the intervals after ``k`` halvings."""
    if k == 0:
        return np.zeros(hi - lo + 1)
    size = 2.0 ** ((SPAN - k + 1) / 2)  # √(length) of the intervals to halve
    if hi - lo > 1:
        first = lo >> 1
        ends = _grid(keys, first, (hi + 1) >> 1, k - 1)
        out = np.empty(2 * ends.size - 1)
        out[::2] = ends
        z = _normal(first + keys[k - 1], np.arange(ends.size - 1))
        out[1::2] = 0.5 * (ends[:-1] + ends[1:] + size * z)
        return out[lo - 2 * first : hi - 2 * first + 1]
    # A single interval. Not necessary: it only saves halving one interval at a time,
    # which takes ten times as long.
    numbers = [((lo >> (k - level)) + keys[level]) % 2**64 for level in range(k)]
    a = b = 0.0
    for level, z in enumerate(_normal(0, np.array(numbers, np.uint64)).tolist()):
        middle = 0.5 * (a + b + 2.0 ** ((SPAN - level) / 2) * z)
        a, b = (middle, b) if (lo >> (k - level - 1)) & 1 else (a, middle)
    return np.array([a, b])
