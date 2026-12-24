"""The `@task` example (examples/analysis_tasks.py): what its tasks measure against what
its bench holds. And a headless run of tasks: it loses no batch and ends cleanly."""

import subprocess
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

from phoq import Setup, analysis
from phoq.engine import trace
from phoq.loading import import_source

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def example(monkeypatch):
    """The example, imported anew: its counts start from nothing, and the tasks it
    registers are gone after the test."""
    monkeypatch.setattr(analysis, "REGISTRY", [])
    return import_source(EXAMPLES / "analysis_tasks.py")


def batches(setup: Setup, count: int):
    """Batches of the setup's time tagger, traced anew for each, as in the lab."""
    rng = np.random.default_rng(1)
    for seq in range(count):
        batch = setup["TAGGER"].acquire(trace(setup), rng)
        batch.seq = seq
        yield batch


def test_the_example_runs_as_the_docs_say():
    run = subprocess.run(
        [sys.executable, "-m", "phoq", "run", str(EXAMPLES / "analysis_tasks.py")],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert (run.returncode, run.stderr) == (0, "")
    for name in ("rates", "g2", "dead_time"):
        said = [
            l for l in run.stdout.splitlines() if l.startswith(f"[{name:<9}] batch")
        ]
        assert [l.split("batch ")[1][0] for l in said] == list("01234")


def test_its_tasks_measure_the_bench(example):
    """While someone turns the attenuator, too: g²(0) stays at 1, and the shortest wait
    is the detectors' dead time."""
    setup, clicks = example.build(), []
    for batch in batches(setup, 45):
        setup["VOA-1"].attenuation_db = 60 + 3 * (batch.seq // 15)
        clicks.append(example.rates(batch))
        light, wait = example.g2(batch), example.dead_time(batch)
    assert clicks[-1]["ch1 [Mcps]"] == round(batch.rates["ch1"] / 1e6, 2)
    assert clicks[-1]["ch1 [Mcps]"] < 0.6 * clicks[0]["ch1 [Mcps]"]
    assert light["error (1σ)"] < 0.01
    assert light["g²(0)"] == pytest.approx(1, abs=4 * light["error (1σ)"])
    assert wait["shortest wait [ns]"] == pytest.approx(setup["SPD-1"].dead_time * 1e9)


def test_a_headless_run_loses_no_batch(example, tmp_path):
    """Neither while a task starts nor when it is slower than the simulation."""
    script = tmp_path / "slow.py"
    script.write_text(
        "import time\nfrom phoq.analysis import task\n\n\n"
        "@task\ndef slow(batch):\n    time.sleep(0.05)\n"
    )
    tasks = analysis.load_tasks(script)
    (slow,) = analysis.Session(example.build(), tasks).run(batches=8, echo=False)
    assert (slow.batches, slow.dropped) == (8, 0)


def test_a_finished_run_leaves_no_thread(example):
    """Python would warn of leaked semaphores if it ended while a thread is still
    cleaning up after a task's queues."""
    before = set(threading.enumerate())
    task = analysis.Task(example.rates.fn)
    analysis.Session(example.build(), [task]).run(batches=2, echo=False)
    assert set(threading.enumerate()) <= before


def test_a_task_that_hangs_is_waited_for_once(example):
    """And then loses its batches, instead of holding up every one that follows."""

    class Worker(analysis.TaskWorker):
        def __init__(self, keeps_up):
            super().__init__(analysis.Task(example.rates.fn))
            self.keeps_up, self.waits = keeps_up, 0

        def wait_idle(self, timeout=0, behind=0):
            self.waits += 1
            return self.keeps_up

        def start(self):
            pass

    session = analysis.Session(example.build(), [])
    session.workers = fine, hangs = Worker(True), Worker(False)
    session.run(batches=6, echo=False)
    assert (fine.waits, hangs.waits) == (6 + 1, 1 + 1)  # and once more at the end
