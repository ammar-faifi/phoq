"""Running experiments: acquire instruments, sweep parameters."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass

import numpy as np

from .core import Component, Setup
from .engine import Network, report, trace


def instruments_of(setup: Setup) -> list[Component]:
    """Every component that can be acquired (oscilloscopes, counters, power meters)."""
    return [c for c in setup if callable(getattr(c, "acquire", None))]


class Results(dict):
    """Instrument name → result object, plus the steady-state ``report`` of the
    network."""

    def __init__(self, *args, report: dict | None = None, **kw):
        super().__init__(*args, **kw)
        self.report = report or {}

    def summary(self) -> str:
        lines = [r.summary() for r in self.values()]
        lines += [f"! {w['text']}" for w in self.report.get("warnings", [])]
        return "\n".join(lines)


@dataclass
class Sweep:
    """The result of :meth:`Runner.sweep`: one parameter's values and what was measured
    at each."""

    component: str
    param: str
    values: np.ndarray
    measured: np.ndarray
    """What the sweep's ``measure`` returned at each value."""

    def plot(self, ax=None, **kw):
        """Matplotlib plot of the measured value against the swept parameter, in the
        dark_background style."""
        import matplotlib.pyplot as plt

        with plt.style.context("dark_background"):
            ax = ax or plt.subplots(figsize=(6, 3.6))[1]
            ax.plot(self.values, self.measured, "o-", **kw)
            ax.set(xlabel=f"{self.component}.{self.param}", ylabel="measured")
        return ax


class Runner:
    """Runs a :class:`Setup` headlessly, with one random generator per runner for what
    the detectors do. With a ``seed`` all of it repeats, as the bench's lasers and
    generators then follow it too (``setup.history_seed``). Every acquisition of an
    instrument goes on where its last one ended, or at the lab clock if that is later: a
    runner never rewinds the bench."""

    def __init__(self, setup: Setup, seed: int | None = None):
        self.setup = setup
        if seed is not None:
            setup.history_seed = seed
        self.rng = np.random.default_rng(seed)
        self.wait = math.inf
        """How long measuring the mean powers may take [s]; the lab sets a limit."""

        self.timeout = Network.timeout
        """How long an oscilloscope may wait for its trigger [s], in Normal mode or for
        a single shot, before it raises a ``TimeoutError``. That is the computer's time,
        as in a VISA timeout. In 2 s a scope behind one detector searches some 1 to 6 ms
        of signal, on a bench with many paths or at a high sample rate far less."""

    def network(self) -> Network:
        net = trace(self.setup)
        net.wait, net.timeout = self.wait, self.timeout
        return net

    def acquire(self, instrument: Component | str, net: Network | None = None):
        inst = self.setup[instrument] if isinstance(instrument, str) else instrument
        return inst.acquire(net or self.network(), self.rng)

    def single(self, instrument: Component | str):
        """Single shot on an oscilloscope: wait for the first trigger, for ``timeout``
        seconds at most, and hold that sweep."""
        inst = self.setup[instrument] if isinstance(instrument, str) else instrument
        return inst.single(self.network(), self.rng)

    def _chosen(self, instruments: Iterable[Component | str]) -> list[Component]:
        """The given instruments, by object or by name; all of them when none are
        given."""
        return [
            self.setup[i] if isinstance(i, str) else i for i in instruments
        ] or instruments_of(self.setup)

    def run(self, *instruments: Component | str) -> Results:
        """Acquire the given instruments (default: all of them) on one snapshot of the
        network."""
        net = self.network()
        chosen = self._chosen(instruments)
        return Results(
            {inst.name: inst.acquire(net, self.rng) for inst in chosen},
            report=report(self.setup, net),
        )

    def sweep(
        self,
        component: Component | str,
        param: str,
        values: Iterable,
        measure: Callable[[Results], float],
        *instruments: Component | str,
    ) -> Sweep:
        """Run once per value of ``component.param`` and collect ``measure(results)``.

        A spectrum analyzer it acquires starts each value on a cleared trace, and the
        trace is left cleared: each reading is one sweep at that value, whatever the
        trace mode, and no value carries into the next.

        Example: ``runner.sweep(voa, "attenuation_db", range(0, 40, 5), lambda r:
        r["OPM-1"].power)``
        """
        comp = self.setup[component] if isinstance(component, str) else component
        original = getattr(comp, param)
        values = list(values)
        analyzers = [i for i in self._chosen(instruments) if hasattr(i, "clear_trace")]
        out = []
        try:
            for v in values:
                setattr(comp, param, v)
                for analyzer in analyzers:
                    analyzer.clear_trace()
                out.append(measure(self.run(*instruments)))
        finally:
            setattr(comp, param, original)
            for analyzer in analyzers:
                analyzer.clear_trace()
        return Sweep(comp.name, param, np.asarray(values), np.asarray(out, dtype=float))

    def average_spectrum(
        self,
        analyzer: Component | str,
        component: Component | str,
        param: str,
        values: Iterable,
    ):
        """Acquire ``analyzer`` once per value of ``component.param`` and power-average
        the spectra (:meth:`~phoq.SpectrumResult.average`); the parameter is restored
        afterward.

        Every sweep starts on a cleared trace and the trace is left cleared, so a trace
        average or max hold on the analyzer neither weighs the first values more nor
        mixes in other settings. Repeat a value for more sweeps at it.

        For a delayed self-homodyne, step a phase shifter in one arm over the bias
        phase: ``runner.average_spectrum(esa, ps, "phase", [0, math.pi / 2])``. The
        θ-dependent part of the beat varies as cos 2θ and sin 2θ, so two settings a
        quarter wave apart cancel it.
        """
        from .instruments import SpectrumResult

        inst = self.setup[analyzer] if isinstance(analyzer, str) else analyzer
        comp = self.setup[component] if isinstance(component, str) else component
        original = getattr(comp, param)
        results = []
        try:
            for v in values:
                setattr(comp, param, v)
                inst.clear_trace()
                results.append(self.acquire(inst))
        finally:
            setattr(comp, param, original)
            inst.clear_trace()
        return SpectrumResult.average(results)
