"""FastAPI server: exposes a live :class:`Setup` and serves the 3D virtual lab as its
visualizer.

All physics runs here. The browser only renders what this server reports and sends edits
back:

* REST (``/api/...``) for the catalog, the setup state and every edit (add/remove parts,
  set parameters, connect/disconnect ports, autoset, save/export). Interactive docs at
  ``/docs``.
* WebSocket ``/ws`` streams ``state`` (after any change), ``report``
  (powers, currents, warnings), ``frame`` (oscilloscope traces, ~15/s), ``counter``
  (photon-counter results, ~1/s) and ``time`` (the wall clock since the session began
  and the lab clock, with every frame of the simulation).
"""

from __future__ import annotations

import asyncio
import json
import math
import threading
import time
from collections import deque
from collections.abc import Generator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import presets
from .analysis import TaskWorker, load_tasks
from .core import Component, Recorder, Setup, _ensure_registry
from .engine import Network, report, trace
from .instruments import Oscilloscope, PhotonCounter, ScopeResult, SpectrumAnalyzer
from .parties import Experiment

FRAME_HZ = 15
"""Frames of the simulation per second at most: one starts every 1/FRAME_HZ."""

SWEEPING = 0.05
"""How long the sweeps may work in every frame [s], all together. One with a
single-photon detector may take several frames (``Oscilloscope.sweep``)."""

LOOKING = 0.01
"""How long the power meters may look at the light in every frame [s]."""

BREATH = 0.01
"""The least time between two frames [s]. An edit has to wait while a frame is computed,
and gets its turn here even where the frames take longer than the beat."""

BLOCK_PAUSE = 0.5
"""From the end of a protocol's block to the start of the next [s]."""

COUNTER_PERIOD = 1.0


class AddBody(BaseModel):
    type: str
    name: str | None = None
    preset: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)


class ParamsBody(BaseModel):
    params: dict[str, Any]


class PresetBody(BaseModel):
    id: str


class ConnectBody(BaseModel):
    a: str
    b: str


class PortBody(BaseModel):
    port: str


class ScriptBody(BaseModel):
    path: str


def _clean(obj):
    """JSON-safe copy (NaN/inf → None, numpy scalars → Python)."""
    if isinstance(obj, dict):
        return {str(k): _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    if isinstance(obj, (np.floating, float)):
        f = float(obj)
        return f if math.isfinite(f) else None
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    return obj


def catalog() -> dict:
    _ensure_registry()
    types = []
    for name, cls in Component.registry.items():
        sample = cls()
        types.append(
            {
                "type": name,
                "category": cls.category,
                "label": cls.label,
                "description": cls.description,
                "prefix": cls.prefix,
                "singleton": cls.singleton,
                "params": [p.spec() for p in cls.param_specs().values()],
                "presets": [p.summary() for p in presets.search(cls)],
                "ports": [
                    {
                        "name": p.name,
                        "kind": p.kind,
                        "direction": p.direction,
                        "label": p.label,
                    }
                    for p in sample.ports.values()
                ],
            }
        )
    return {"types": types}


class LabSession:
    """The live setup shared by all browser clients."""

    def __init__(
        self,
        setup: Setup,
        save_path: Path | None = None,
        seed: int | None = None,
        tasks=(),
        parties=None,
        block_period: float | None = None,
    ):
        self.setup = setup
        self.lock = threading.RLock()
        self.experiment = (
            Experiment(
                setup, parties, tasks, seed, lock=self.lock, block_period=block_period
            )
            if parties
            else None
        )
        self.task_workers: list[TaskWorker] = (
            [] if parties else [TaskWorker(t) for t in tasks]
        )
        self.batch_seq = 0
        self.console_full = True
        """Send every console's whole buffer on the next tick."""

        self.save_path = save_path
        if seed is not None:
            setup.history_seed = seed
        self.rng = np.random.default_rng(seed if seed is not None else setup.seed)
        self.clients: set[WebSocket] = set()
        self.outbox: deque[dict] = deque()
        """Messages that go out with the next frame: the counts of the protocol's blocks,
        which run beside the frames, and their errors."""

        self.version = 0
        self.state_dirty = True
        self.save_at = 0.0
        self.last_counter = 0.0
        self.esa_next: dict[str, float] = {}
        """When each spectrum analyzer sweeps next."""

        self.sent: dict[str, ScopeResult] = {}
        """Scope → the sweep streamed last, which its screen still shows."""

        self.sweeps: dict[str, Generator] = {}
        """The sweeps under way, by instrument."""

        self.again: set[str] = set()
        """Instruments whose sweep under way a change of the bench started again."""

        self.started = time.monotonic()
        """When the session began: the wall clock sent with every frame counts from here,
        and without a protocol so does the lab clock (``setup.clock``)."""

        setup.on_change(self._changed)

    def _changed(self, event, component, param) -> None:
        if not (isinstance(component, Oscilloscope) and param in component.late_params):
            self._start_sweeps_again(event, component)
        for inst in self.setup.of_type(Recorder):
            # A change shows at once, not when a long record is over. A protocol's time
            # taggers go by its blocks.
            if (
                self.experiment is None or not isinstance(inst, PhotonCounter)
            ) and inst.next_start() > self.setup.clock:
                inst.restart()
        self.version += 1
        self.state_dirty = True
        if self.save_path is not None:
            self.save_at = time.monotonic() + 0.4

    def _start_sweeps_again(self, event, component) -> None:
        """Start the sweeps under way again, for their bench is no longer the one there
        is. A setting of another part does that once per sweep at most, or a protocol,
        which loads new patterns with every block, would never let one finish."""
        for name in list(self.sweeps):
            own = event != "param" or component is None or component.name == name
            if own or name not in self.again:
                self.sweeps.pop(name, None)
                self.again.add(name)

    @property
    def workers(self) -> list:
        return self.experiment.workers if self.experiment else self.task_workers

    @property
    def parties(self) -> list:
        """The classes of the parties that run on the setup."""
        return [w.cls for w in self.experiment.party_workers] if self.experiment else []

    def laptops(self) -> list[dict]:
        if self.experiment:
            return self.experiment.laptops()
        return [{"name": "LAB", "kind": "lab"}] if self.task_workers else []

    def start_workers(self) -> None:
        if self.experiment:
            self.experiment.start()
        else:
            for w in self.task_workers:
                w.start()

    def network(self) -> Network:
        """The setup traced. Its mean powers go on from the last frame's."""
        net = trace(self.setup)
        net.wait = LOOKING
        return net

    # ---- views -----------------------------------------------------------------------
    def state(self) -> dict:
        with self.lock:
            comps = []
            for c in self.setup:
                comps.append(
                    {
                        "name": c.name,
                        "type": type(c).__name__,
                        "category": c.category,
                        "plug": (
                            c.is_plug
                        ),  # mates straight onto a port: the lab draws it there
                        "label": c.label,
                        "params": c.params,
                        "preset": c.preset,
                        "preset_title": c.preset_info.title,
                        "provenance": c.provenance(),
                        "limits": c.limits,
                        "fields": (
                            c.ui_fields()
                            + [k for k in c.param_specs() if k.startswith("connector")]
                        ),
                        "info": c.info(),
                        "units": c.param_units(),
                        "ports": [p.to_dict() for p in c.ports.values()],
                    }
                )
            spares = [p.path for p in self.setup.spare_ports()]
            return _clean(
                {
                    "name": self.setup.name,
                    "version": self.version,
                    "settings": [
                        p.spec() | {"value": getattr(self.setup, key)}
                        for key, p in self.setup.param_specs().items()
                    ],
                    "components": comps,
                    "connections": [
                        [a.path, b.path] for a, b in self.setup.connections()
                    ],
                    "save_path": str(self.save_path) if self.save_path else None,
                    "laptops": self.laptops(),
                    "spares": spares,  # unused optical ports a terminator could cap
                }
            )

    def is_over(self, inst) -> bool:
        """Whether the lab clock has reached the end of an instrument's last record: a
        record of 10 s takes 10 s, as on a bench. A protocol's blocks take the lab far
        longer than they last, so there the instruments do not wait."""
        return self.experiment is not None or inst.next_start() <= self.setup.clock

    def sweep(self, inst, net: Network):
        """An instrument's next result, or None while its sweep goes on in the next
        frame or its last one is not over yet. One that waits for its trigger goes from
        search to search, for as long as the frame allows, until it comes."""
        name = inst.name
        until = time.monotonic() + SWEEPING / len(self.sweeps.keys() | {name})
        while True:
            if name not in self.sweeps:
                if not self.is_over(inst):
                    return None
                self.sweeps[name] = inst.sweep(net, self.rng)
            try:
                next(self.sweeps[name])
            except StopIteration as end:
                del self.sweeps[name]
                self.again.discard(name)
                if inst.waiting_since is None:
                    return end.value
            except Exception:
                del self.sweeps[name]
                raise
            if time.monotonic() >= until:
                return None

    def tick(self, with_counters: bool) -> list[dict]:
        """One streaming step: state (if changed), report, scope frames and, without a
        protocol, the counters."""
        msgs = []
        elapsed = time.monotonic() - self.started
        with self.lock:
            # the lab clock runs with the wall clock; a protocol run steps it block by
            # block instead (Experiment._clock)
            if self.experiment is None:
                self.setup.set_clock(elapsed, "wall clock")
            lab = {"clock": self.setup.clock, "clock_source": self.setup.clock_source}
            net = self.network()
            rep = report(self.setup, net)
            if self.experiment:
                rep["warnings"][:0] = [
                    {"level": "warn", "text": text} for text in self.experiment.notes()
                ]
            msgs.append({"type": "report", "report": rep})
            for inst in self.setup.of_type(Oscilloscope):
                if inst.running or inst.armed:
                    res = self.sweep(inst, net)
                    if res is not None and inst.armed:
                        inst.hold(res)
                shown = inst.screen
                if shown is not None and shown is not self.sent.get(inst.name):
                    self.sent[inst.name] = shown
                    msgs.append({"type": "frame", "frame": shown.to_json()})
                if inst.waiting_since is not None:
                    until = inst.recorded_until
                    wait = {
                        "instrument": inst.name,
                        "searched": float(until - inst.waiting_since),
                        "behind": max(0.0, float(self.setup.clock - until)),
                    }
                    msgs.append({"type": "wait", "wait": wait})
            for inst in self.setup.of_type(SpectrumAnalyzer):
                now = time.monotonic()
                due = now >= self.esa_next.get(inst.name, 0.0)
                if inst.running and (due or inst.name in self.sweeps):
                    res = self.sweep(inst, net)
                    took = time.monotonic() - now
                    # long sweeps run less often
                    self.esa_next[inst.name] = now + max(0.2, 3 * took)
                    if res is not None:
                        msgs.append({"type": "frame", "frame": res.to_json()})
            if self.experiment is None and with_counters:
                for inst in self.setup.of_type(PhotonCounter):
                    wired = any(p.peer for p in inst.ports.values())
                    if inst.running and wired and self.is_over(inst):
                        res = inst.acquire(net, self.rng)
                        res.seq = self.batch_seq
                        msgs.append({"type": "counter", "counter": res.to_json()})
                        # the user's analysis tasks get every batch
                        for w in self.task_workers:
                            if w.task.accepts(inst.name):
                                w.send(res)
                if any(
                    w.task.accepts(i.name)
                    for w in self.task_workers
                    for i in self.setup.of_type(PhotonCounter)
                ):
                    self.batch_seq += 1
            full = self.console_full
            self.console_full = False
            for w in self.workers:
                if full or w.has_news():
                    msgs.append({"type": "console", "console": w.snapshot(full)})
            if self.state_dirty:  # last, so a capture's new mode rides along
                self.state_dirty = False
                msgs.insert(0, {"type": "state", "state": self.state()})
        elapsed = time.monotonic() - self.started  # as it goes out
        times = {"elapsed": elapsed, **lab, "limit": FRAME_HZ}
        msgs.append({"type": "time", "time": times})
        return [_clean(m) for m in msgs]

    def save(self) -> Path | None:
        if self.save_path is None:
            return None
        with self.lock:
            self.setup.save(self.save_path)
        return self.save_path

    def worker(self, name: str):
        for w in self.workers:
            if w.name == name:
                return w
        raise KeyError(f"no process named {name!r}")

    def add_script(self, path: str) -> list[TaskWorker]:
        """Load a script's tasks and start them (a task with the same name replaces the
        old one)."""
        pool = self.experiment.task_workers if self.experiment else self.task_workers
        added = []
        for t in load_tasks(path):
            old = next((w for w in pool if w.name == t.name), None)
            if old is not None:
                old.stop()
                pool.remove(old)
            w = TaskWorker(t)
            w.start()
            pool.append(w)
            added.append(w)
        self.console_full = True
        self.state_dirty = True
        return added

    async def broadcast(self, msgs: list[dict]) -> None:
        for ws in list(self.clients):
            try:
                for m in msgs:
                    await ws.send_text(json.dumps(m))
            except Exception:
                self.clients.discard(ws)

    async def stream(self) -> None:
        """Keep the lab going: its frames and, beside them, a protocol's blocks."""
        async with asyncio.TaskGroup() as loops:
            loops.create_task(self._frames())
            if self.experiment:
                loops.create_task(self._blocks())

    async def _frames(self) -> None:
        due = time.monotonic()
        while True:
            due = next_frame(due, time.monotonic())
            await asyncio.sleep(due - time.monotonic())
            if self.save_at and time.monotonic() >= self.save_at:
                self.save_at = 0.0
                await asyncio.to_thread(self.save)
            if not self.clients:
                continue
            now = time.monotonic()
            with_counters = now - self.last_counter >= COUNTER_PERIOD
            if with_counters:
                self.last_counter = now
            try:
                msgs = await asyncio.to_thread(self.tick, with_counters)
            except Exception as exc:  # keep streaming; show the problem in the UI
                msgs = [_problem(exc)]
            while self.outbox:
                msgs.append(self.outbox.popleft())
            await self.broadcast(msgs)

    async def _blocks(self) -> None:
        """Run the protocol while a browser watches, each block in a thread of its own."""
        while True:
            await asyncio.sleep(BREATH if self.clients else 1 / FRAME_HZ)
            if not self.clients:
                continue
            try:
                if not await asyncio.to_thread(self._block):
                    continue  # the parties aren't ready
            except Exception as exc:
                self.outbox.append(_problem(exc))
            await asyncio.sleep(BLOCK_PAUSE)

    def _block(self) -> bool:
        """Advance the protocol by at most one block; True when one was recorded."""
        batches = self.experiment.poll()
        if batches is None:
            return False
        for res in batches.values():
            self.outbox.append(_clean({"type": "counter", "counter": res.to_json()}))
        return True


def _problem(exc: Exception) -> dict:
    return {"type": "error", "message": f"{type(exc).__name__}: {exc}"}


def next_frame(due: float, now: float) -> float:
    """When the next frame starts, after one that was due at ``due`` and is sent
    ``now``: on the beat, or a BREATH from now where that one took too long. The beat
    then goes on from there, without a burst of frames to catch up."""
    return max(due + 1 / FRAME_HZ, now + BREATH)


def default_web_dir() -> Path | None:
    """The virtual lab shipped inside the package (``phoq/web``)."""
    web = Path(__file__).resolve().parent / "web"
    return web if (web / "index.html").exists() else None


def create_app(
    setup: Setup,
    *,
    save_path: Path | None = None,
    web_dir: Path | None = None,
    seed: int | None = None,
    tasks=(),
    parties=None,
    block_period: float | None = None,
) -> FastAPI:
    session = LabSession(setup, save_path, seed, tasks, parties, block_period)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await asyncio.to_thread(session.start_workers)
        task = asyncio.create_task(session.stream())
        yield
        task.cancel()
        for w in session.workers:
            w.stop()
        session.save()

    app = FastAPI(
        debug=True,
        title="phoq",
        description="Headless optics lab with a live 3D visualizer",
        lifespan=lifespan,
    )
    app.state.session = session
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
    )

    @app.middleware("http")
    async def revalidate_assets(request, call_next):
        # Browsers otherwise keep stale copies of the visualizer's JS modules after an
        # update.
        response = await call_next(request)
        if not request.url.path.startswith("/api"):
            response.headers.setdefault("Cache-Control", "no-cache")
        return response

    def guarded(fn, *args, **kw):
        try:
            with session.lock:
                return fn(*args, **kw)
        except KeyError as e:
            raise HTTPException(404, str(e).strip("'\"")) from None
        except (ValueError, TypeError) as e:
            raise HTTPException(422, str(e)) from None
        except (ConnectionError, TimeoutError) as e:
            raise HTTPException(409, str(e)) from None

    @app.get("/api/catalog")
    def get_catalog():
        return catalog()

    @app.get("/api/state")
    def get_state():
        return session.state()

    @app.get("/api/report")
    def get_report():
        return _clean(guarded(lambda: report(session.setup, session.network())))

    @app.patch("/api/setup")
    def set_bench(body: ParamsBody):
        """The bench's own settings: how its power meters average."""

        def change():
            for key, value in body.params.items():
                if key not in Setup.param_specs():
                    raise KeyError(f"the setup has no setting {key!r}")
                setattr(session.setup, key, value)

        guarded(change)
        return {"ok": True}

    @app.post("/api/components")
    def add_component(body: AddBody):
        def add():
            _ensure_registry()
            cls = Component.lookup(body.type)
            if cls is None:
                raise KeyError(f"unknown component type {body.type!r}")
            return session.setup.add(
                cls(body.name, preset=body.preset, **body.params)
            ).name

        return {"name": guarded(add)}

    @app.patch("/api/components/{name}")
    def set_params(name: str, body: ParamsBody):
        guarded(lambda: session.setup[name].set(**body.params))
        return {"ok": True, "params": _clean(session.setup[name].params)}

    @app.post("/api/components/{name}/preset")
    def set_preset(name: str, body: PresetBody):
        guarded(lambda: session.setup[name].apply_preset(body.id))
        comp = session.setup[name]
        return {"ok": True, "preset": comp.preset, "params": _clean(comp.params)}

    @app.get("/api/presets")
    def list_presets(
        component: str | None = None, vendor: str | None = None, q: str | None = None
    ):
        return {
            "presets": [
                p.summary() for p in presets.search(component, vendor=vendor, text=q)
            ]
        }

    @app.get("/api/presets/{preset_id:path}")
    def get_preset(preset_id: str):
        return _clean(guarded(presets.get, preset_id).to_dict())

    @app.delete("/api/components/{name}")
    def remove_component(name: str):
        guarded(session.setup.remove, name)
        return {"ok": True}

    @app.post("/api/connections")
    def connect(body: ConnectBody):
        fiber = guarded(session.setup.connect, body.a, body.b)
        return {"ok": True, "fiber": fiber.name if fiber is not None else None}

    @app.post("/api/disconnect")
    def disconnect(body: PortBody):
        guarded(session.setup.disconnect, body.port)
        return {"ok": True}

    @app.post("/api/terminate-spares")
    def terminate_spares():
        caps = guarded(session.setup.terminate_spares)
        return {"ok": True, "caps": [c.name for c in caps]}

    @app.post("/api/instruments/{name}/autoset")
    def autoset(name: str):
        def run():
            inst = session.setup[name]
            if not hasattr(inst, "autoset"):
                raise ValueError(f"{name} has no autoset")
            inst.autoset(session.network(), session.rng)

        guarded(run)
        return {"ok": True}

    @app.post("/api/instruments/{name}/single")
    def single(name: str):
        """Arm an oscilloscope (the first triggered sweep is captured, shown and held),
        or cancel a pending one."""

        def run():
            inst = session.setup[name]
            if not hasattr(inst, "arm"):
                raise ValueError(f"{name} has no single-shot mode")
            inst.disarm() if inst.armed else inst.arm()
            return inst.armed

        return {"armed": guarded(run)}

    @app.post("/api/instruments/{name}/clear")
    def clear_trace(name: str):
        """Restart a spectrum analyzer's trace averaging or max hold."""

        def run():
            inst = session.setup[name]
            if not hasattr(inst, "clear_trace"):
                raise ValueError(f"{name} has no trace to clear")
            inst.clear_trace()

        guarded(run)
        return {"ok": True}

    @app.post("/api/run")
    def run_all():
        from .runner import Runner

        def run():
            runner = Runner(session.setup)
            runner.rng, runner.wait = session.rng, LOOKING
            return runner.run()

        results = guarded(run)
        return _clean(
            {
                "summary": results.summary(),
                "results": {k: v.to_json() for k, v in results.items()},
            }
        )

    @app.get("/api/tasks")
    def list_tasks():
        return {
            "tasks": [w.snapshot(full=False) | {"lines": []} for w in session.workers]
        }

    @app.post("/api/tasks")
    def add_tasks(body: ScriptBody):
        def run():
            return [w.task.name for w in session.add_script(body.path)]

        try:
            return {"tasks": guarded(run)}
        except FileNotFoundError as e:
            raise HTTPException(404, str(e)) from None

    @app.post("/api/tasks/{name}/{action}")
    def task_action(name: str, action: str):
        def run():
            w = session.worker(name)
            if action not in ("restart", "stop", "start", "clear"):
                raise ValueError(
                    f"unknown action {action!r} (restart, stop, start, clear)"
                )
            return w

        w = guarded(run)
        if action == "clear":
            w.clear()
        if action in ("restart", "stop"):
            # beside the frames: a party may need its instruments to finish what it does
            w.stop()
        if action in ("restart", "start"):
            guarded(w.start)
        session.console_full = True
        return {"status": w.status}

    @app.post("/api/save")
    def save():
        if session.save_path is None:
            raise HTTPException(400, "server was started without a save path")
        return {"path": str(session.save())}

    @app.get("/api/export/python", response_class=PlainTextResponse)
    def export_python():
        return guarded(session.setup.to_python)

    @app.get("/api/export/json")
    def export_json():
        return guarded(session.setup.to_dict)

    @app.get("/api/export/bom", response_class=PlainTextResponse)
    def export_bom():
        from .bom import bill_of_materials

        text = guarded(lambda: bill_of_materials(session.setup).to_markdown())
        return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")

    @app.get("/api/export/schematic", response_class=PlainTextResponse)
    def export_schematic():
        from .drawing import schematic

        text = guarded(lambda: schematic(session.setup, session.parties).to_svg())
        return PlainTextResponse(text, media_type="image/svg+xml")

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        await ws.accept()
        session.clients.add(ws)
        session.state_dirty = True
        session.sent.clear()  # a new client gets what is on the scopes' screens too
        session.console_full = True  # … and every console's history
        try:
            while True:
                await ws.receive_text()  # clients only listen; keeps the socket open
        except WebSocketDisconnect:
            pass
        finally:
            session.clients.discard(ws)

    web_dir = web_dir or default_web_dir()
    if web_dir is not None:
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="virtual-lab")
    return app


def serve(
    setup: Setup,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    save_path: Path | None = None,
    web_dir: Path | None = None,
    seed: int | None = None,
    tasks=(),
    parties=None,
    block_period: float | None = None,
) -> None:
    import uvicorn

    app = create_app(
        setup,
        save_path=save_path,
        web_dir=web_dir,
        seed=seed,
        tasks=tasks,
        parties=parties,
        block_period=block_period,
    )
    uvicorn.run(app, host=host, port=port, log_level="warning")
