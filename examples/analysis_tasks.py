"""Your own analysis of a time tagger's clicks, live beside the experiment: `@task`.

Put `@task` on a function, and it gets every batch of clicks a time tagger records. What
it prints goes to its console, and a dict it returns shows as live read-outs. Each task
runs in a process of its own, so a slow or failing one never holds up the lab.

    uv run phoq run examples/analysis_tasks.py    # headless, five batches
    uv run phoq serve examples/analysis_tasks.py --analysis examples/analysis_tasks.py

`serve` takes the bench first and then the tasks, here from one file. Open Laptops to
watch them. After an edit to a task, its Restart button runs the new code.
"""

import math
from collections import Counter

import numpy as np

from phoq import Attenuator, Coupler, Laser, PhotonCounter, Setup, SinglePhotonDetector
from phoq.analysis import Session, task


# ---- three tasks ---------------------------------------------------------------------
@task
def rates(batch):
    """The click rate on each channel, printed and returned."""
    shown = {f"{ch} [Mcps]": round(rate / 1e6, 2) for ch, rate in batch.rates.items()}
    print(f"batch {batch.seq}: {shown}")
    return shown


total = Counter()
"""Coincidences so far, found and expected: a task's variables last from batch to
batch, until it is restarted."""


@task
def g2(batch):
    """g²(0): the coincidences found over those expected by chance, 1 for laser light.
    Its error shrinks as the batches add up."""
    chance = batch.counts["ch1"] * batch.counts["ch2"] / batch.slots
    total.update(found=batch.coincidences("ch1", "ch2"), chance=chance)
    ratio = total["found"] / total["chance"]
    error = math.sqrt(total["found"]) / total["chance"]
    print(f"batch {batch.seq}: g²(0) = {ratio:.3f} ± {error:.3f}")
    return {"g²(0)": ratio, "error (1σ)": error}


@task
def dead_time(batch):
    """The shortest wait between two clicks: the detector's dead time. Time stamps are in
    seconds and run on from batch to batch."""
    wait = np.diff(batch.timestamps("ch1")).min(initial=math.inf) * 1e9
    print(f"batch {batch.seq}: shortest wait on CH1 {wait:.3g} ns")
    return {"shortest wait [ns]": wait}


# ---- a bench to try them on ----------------------------------------------------------
def build() -> Setup:
    """A weak pulsed laser on a 50:50 coupler, with a detector on each output. Turn VOA-1
    in the lab: the rates follow, and g²(0) stays at 1."""
    setup = Setup("Two detectors behind a coupler", seed=1)
    laser = setup.add(Laser("LD-1", power_dbm=-20, rep_rate=100e6, pulse_width=100e-12))
    split, tagger = Coupler("BS-1"), PhotonCounter("TAGGER", slots=100_000)
    detector = dict(efficiency=0.8, dead_time=50e-9)
    laser >> Attenuator("VOA-1", attenuation_db=60) >> split.a1
    split.b1 >> SinglePhotonDetector("SPD-1", **detector) >> tagger.ch1
    split.b2 >> SinglePhotonDetector("SPD-2", **detector) >> tagger.ch2
    setup.terminate_spares()
    return setup


if __name__ == "__main__":
    Session(build()).run(batches=5)
