"""Times on the lab clock, without the rounding of large numbers.

Python and NumPy store a time as an IEEE 754 double-precision number (``float64``): 53
significant bits, about 16 digits. The larger the number, the coarser its last bit:
after a day on the lab clock, times are rounded to the nearest 15 ps. That blurs a short
laser pulse, and is more than a period of a 100 GHz beat. A record therefore keeps its
start as a fraction of two whole numbers, which is never rounded, and in ``float64``
only how long after it each sample is.
"""

from __future__ import annotations

from fractions import Fraction

import numpy as np


class LabTimes(np.lib.mixins.NDArrayOperatorsMixin):
    """Times on the lab clock [s]: ``start`` as a fraction, ``after`` in ``float64``.

    phoq's parts ask for :meth:`periods`, which loses no precision late on the clock. To
    all other code this is an array of absolute times in ``float64`` (``np.asarray(t)``
    makes it one), rounded to the nearest 0.5 ps after an hour and 15 ps after a day.
    Adding a number or an array moves the times. The difference of two ``LabTimes``
    subtracts the fractions first, so it keeps its precision. A single one, ``t[0]``, is
    a number.
    """

    def __init__(self, start, after):
        if isinstance(start, np.integer):  # a Fraction of int64 overflows
            start = int(start)
        self.start = start if isinstance(start, Fraction) else Fraction(start)
        """What they are counted from [s], never rounded: as a rule, their record's
        start."""

        self.after = np.asarray(after, dtype=float)
        """How long after it each time is [s]: small numbers, so little rounding."""

    @classmethod
    def of(cls, t) -> LabTimes:
        """``t`` itself, or an ordinary array of absolute times [s] as ``LabTimes``."""
        return t if isinstance(t, cls) else cls(0, t)

    def periods(self, f: float) -> tuple[int, np.ndarray]:
        """``(n, x)``: the number of periods of the frequency ``f`` [Hz] that were over
        at the start, and the times counted from the end of the last one [s]. So each
        time is ``n + x·f`` periods after the lab clock's zero. ``n`` is a whole number
        of any size and ``x`` within a period of ``after``, so neither loses precision
        late on the clock."""
        p, q = float(f).as_integer_ratio()
        whole = self.start.denominator * q
        n, rest = divmod(self.start.numerator * p, whole)
        return n, self.after + rest / whole / f if rest else self.after

    def since(self, start) -> np.ndarray:
        """How long after another instant each time is [s]. The starts are subtracted as
        fractions, so only the difference is rounded."""
        apart = self.start - Fraction(start)
        return self.after + float(apart) if apart else self.after

    # ---- as an array -----------------------------------------------------------------
    def __array__(self, dtype=None, copy=None) -> np.ndarray:
        """The absolute times [s], rounded to ``float64``."""
        return np.array(self.since(0), dtype=dtype, copy=copy)

    def __array_ufunc__(self, ufunc, method, *inputs, **kw):
        if isinstance(kw.get("out", (None,))[0], LabTimes):  # t += 1 makes new times
            del kw["out"]
        if ufunc in (np.add, np.subtract) and method == "__call__" and not kw:
            a, b = inputs
            match isinstance(a, LabTimes), isinstance(b, LabTimes):
                case True, False:
                    return LabTimes(a.start, ufunc(a.after, b))
                case False, True if ufunc is np.add:
                    return LabTimes(b.start, a + b.after)
                case True, True if ufunc is np.subtract:
                    return a.since(b.start) - b.after
        plain = (np.asarray(x) if isinstance(x, LabTimes) else x for x in inputs)
        return getattr(ufunc, method)(*plain, **kw)

    def __getitem__(self, key):
        after = self.after[key]
        if np.ndim(after):
            return LabTimes(self.start, after)
        return after + float(self.start)

    def __float__(self) -> float:
        return float(self.since(0))

    def __len__(self) -> int:
        return len(self.after)

    def __iter__(self):
        return iter(np.asarray(self))

    def __getattr__(self, name: str):
        """All else that an array has."""
        if name.startswith("__") or name in ("start", "after"):  # as copying asks for
            raise AttributeError(name)
        same = name in ("shape", "size", "ndim", "dtype")
        return getattr(self.after if same else np.asarray(self), name)

    def __repr__(self) -> str:
        return f"LabTimes({float(self.start)!r}, {self.after!r})"
