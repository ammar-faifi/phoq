"""Command line: ``phoq {run,serve,export,catalog,presets,docs} ...``."""

from __future__ import annotations

import argparse
import ast
import os
import runpy
import sys
import webbrowser
from importlib.util import find_spec
from pathlib import Path

from .core import Setup

BLOCK_PERIOD = {
    "type": float,
    "default": None,
    "metavar": "SECONDS",
    "help": (
        "time from one protocol block's start to the next, dead time included: the"
        " lab clock steps by it. It has to be a whole number of the time taggers'"
        " records (default: one)"
    ),
}
"""The ``--block-period`` option of ``phoq run`` and ``phoq serve``."""


def _check_block_period(args, parties, setup: Setup, cmd: str) -> None:
    """A --block-period needs parties, and a whole number of the time taggers' records;
    anything else ends here with a one-line message."""
    if args.block_period is None:
        return
    if not parties:
        sys.exit(
            f"phoq {cmd}: --block-period spaces a protocol's blocks; give one with"
            " --protocol or --party"
        )
    from .parties import check_block_period

    try:
        check_block_period(setup, args.block_period)
    except ValueError as e:
        sys.exit(f"phoq {cmd}: {e}")


def _load(path: str | None) -> Setup:
    return Setup.load(path) if path else Setup("untitled")


def _tasks(paths):
    from .analysis import load_tasks

    return [t for p in paths for t in load_tasks(p)]


def _parties_and_setup(args):
    """Parties from --protocol / --party, and the setup from the file or the protocol's
    build()."""
    from .parties import load_parties, load_protocol

    parties, protocol = [], None
    if getattr(args, "protocol", None):
        protocol = load_protocol(args.protocol)
        parties += list(protocol.PARTIES)
    for path in getattr(args, "party", None) or []:
        parties += load_parties(path)
    if args.file:
        setup = _load(args.file)
    elif protocol is not None:
        setup = protocol.build()
    else:
        setup = Setup("untitled")
    return parties, setup


def _main_guard(path: Path) -> bool:
    """Whether a script has a module-level ``if __name__ == "__main__":`` block."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except OSError, SyntaxError, ValueError:
        return False
    for node in tree.body:
        test = node.test if isinstance(node, ast.If) else None
        if isinstance(test, ast.Compare) and [type(op) for op in test.ops] == [ast.Eq]:
            sides = {
                s.id if isinstance(s, ast.Name) else s.value
                for s in (test.left, *test.comparators)
                if isinstance(s, (ast.Name, ast.Constant))
            }
            if sides == {"__name__", "__main__"}:
                return True
    return False


def _run_script(path: str, argv: list[str]) -> None:
    """Run a script as ``python path argv…`` does: as ``__main__``, with ``sys.argv``
    set and the script's directory first on ``sys.path``."""
    saved = sys.argv[:], sys.path[:]
    sys.argv = [path, *argv]
    sys.path.insert(0, os.path.dirname(os.path.abspath(path)))
    try:
        runpy.run_path(os.path.abspath(path), run_name="__main__")
    finally:
        sys.argv, sys.path[:] = saved


def _package_protocol(args) -> None:
    """A package directory that defines ``PARTIES`` runs its protocol, as with
    ``--protocol``, unless ``--protocol``, ``--party`` or ``--analysis`` says what runs;
    the directory stays the setup either way."""
    if not (args.protocol or args.party or args.analysis) and _is_protocol(args.file):
        args.protocol = args.file


def _is_protocol(path: str | None) -> bool:
    """Whether a path is a package directory that defines ``PARTIES``."""
    from .loading import import_source

    if not path or not (Path(path) / "__init__.py").is_file():
        return False
    return hasattr(import_source(path), "PARTIES")


def _more_options(args) -> None:
    """Options given after a setup that is no script: phoq run's own."""
    p = argparse.ArgumentParser(prog=f"phoq run {args.file}", add_help=False)
    p.add_argument("--presets", action="append", default=[], metavar="DIR")
    more = _run_options(p).parse_args(args.args)
    for key, value in vars(more).items():
        if isinstance(value, list):
            setattr(args, key, [*getattr(args, key), *value])
        elif value is not None:
            setattr(args, key, value)
    if more.presets:
        from . import presets

        for d in more.presets:
            presets.add_path(d)


def cmd_run(args) -> None:
    target = args.file
    modes = args.protocol or args.party or args.analysis or args.instrument or args.plot
    if target and target.endswith(".py") and not modes and _main_guard(Path(target)):
        if any(v is not None for v in (args.seed, args.blocks, args.block_period)):
            sys.exit(
                f"phoq run: {target} runs its own main block, which --seed, --blocks"
                " and --block-period do not reach; give the script's own options after"
                " its name"
            )
        _run_script(target, args.args)
        return
    if args.args:
        _more_options(args)
    _package_protocol(args)
    blocks = 10 if args.blocks is None else args.blocks
    parties, setup = _parties_and_setup(args)
    _check_block_period(args, parties, setup, "run")
    print(setup.describe(), "\n")
    tasks = _tasks(args.analysis)
    if parties:
        from .parties import Experiment

        print(
            f"parties: {', '.join(p.name for p in parties)}"
            + (f" · tasks: {', '.join(t.name for t in tasks)}" if tasks else "")
            + f" — {blocks} blocks\n"
        )
        Experiment(
            setup, parties, tasks, seed=args.seed, block_period=args.block_period
        ).run(blocks)
        return
    if tasks:
        from .analysis import Session

        print(f"analysis: {', '.join(t.name for t in tasks)} — {blocks} batches\n")
        Session(setup, tasks, seed=args.seed).run(blocks)
        return
    try:
        results = setup.run(*args.instrument, seed=args.seed)
    except TimeoutError as e:  # an oscilloscope waited for its trigger in vain
        sys.exit(f"phoq run: {e}")
    print(results.summary())
    if args.plot:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        plt.style.use("dark_background")

        scopes = [r for r in results.values() if hasattr(r, "plot")]
        if not scopes:
            print("no oscilloscope in this setup; nothing to plot", file=sys.stderr)
            return
        fig, axes = plt.subplots(
            len(scopes), 1, figsize=(8, 3.4 * len(scopes)), squeeze=False
        )
        for ax, r in zip(axes[:, 0], scopes):
            r.plot(ax)
        fig.tight_layout()
        fig.savefig(args.plot, dpi=140)
        print(f"\nsaved {args.plot}")


def cmd_serve(args) -> None:
    from .server import serve

    _package_protocol(args)
    parties, setup = _parties_and_setup(args)
    _check_block_period(args, parties, setup, "serve")
    if args.no_save:
        save = None
    elif args.save:
        save = Path(args.save)
    elif args.file and args.file.endswith(".json"):
        save = Path(args.file)
    else:
        save = (
            Path(args.file).with_suffix(".json")
            if args.file
            else Path("lab_setup.json")
        )
    url = f"http://{args.host}:{args.port}"
    print(f"phoq · {setup!r}")
    print(f"  virtual lab  {url}")
    print(f"  API docs     {url}/docs")
    print(f"  autosave     {save or 'off'}")
    if args.open:
        webbrowser.open(url)
    tasks = _tasks(args.analysis)
    if tasks:
        print(f"  analysis     {', '.join(t.name for t in tasks)}")
    if parties:
        print(
            f"  parties      {', '.join(p.name for p in parties)} (classical channel on"
            " localhost TCP)"
        )
    serve(
        setup,
        host=args.host,
        port=args.port,
        save_path=save,
        web_dir=Path(args.web) if args.web else None,
        seed=args.seed,
        tasks=tasks,
        parties=parties or None,
        block_period=args.block_period,
    )


def cmd_export(args) -> None:
    if not args.file and not args.protocol:
        sys.exit("phoq export: give a setup's file, or a protocol with --protocol")
    if args.format == "schematic" and not args.protocol and _is_protocol(args.file):
        args.protocol = args.file  # for its parties' frames, and those of any --party
    parties, setup = _parties_and_setup(args)
    if args.format == "json":
        import json

        text = json.dumps(setup.to_dict(), indent=2, ensure_ascii=False) + "\n"
    elif args.format == "bom":
        from .bom import bill_of_materials

        text = bill_of_materials(setup).to_markdown()
    elif args.format == "schematic":
        from .drawing import schematic

        text = schematic(setup, parties).to_svg()
    else:
        text = setup.to_python()
    if args.output:
        # µ, Ω and π: the same bytes on every system
        Path(args.output).write_text(text, encoding="utf-8")
        print(f"wrote {args.output}")
    else:
        print(text)


def cmd_catalog(args) -> None:
    from .server import catalog

    for t in catalog()["types"]:
        print(f"{t['type']:<22} {t['label']} — {t['description']}")
        ports = ", ".join(
            p["name"] + ("*" if p["kind"] == "electrical" else "") for p in t["ports"]
        )
        print(f"{'':<22} ports: {ports}")
        print(f"{'':<22} params: {', '.join(p['name'] for p in t['params'])}")
        parts = [p["id"] for p in t["presets"] if p["tier"] != "generic"]
        print(f"{'':<22} presets: generic{', ' + ', '.join(parts) if parts else ''}\n")


def cmd_presets(args) -> None:
    from . import presets

    if args.paths:
        for origin, d in presets.search_path():
            print(f"{origin:<16} {d}{'' if d.is_dir() else '   (absent)'}")
        return
    if args.id:
        try:
            print(presets.get(args.id).describe())
        except KeyError as e:
            sys.exit(str(e).strip("'\""))
        return
    rows = presets.search(
        args.type, vendor=args.vendor, text=args.search, generic=not args.no_generic
    )
    problems = []
    for p in rows:
        bad = presets.check(p)
        problems += bad
        print(f"{p.id:<28} {p.component:<22} {p.title}{'   !' if bad else ''}")
        if p.description:
            print(f"{'':<28} {p.description}")
    if problems:
        print("\nproblems:\n  " + "\n  ".join(problems))
        sys.exit(1)


def cmd_docs(args) -> None:
    missing = [name for name in ("sphinx", "furo") if find_spec(name) is None]
    if missing:
        sys.exit(
            f"phoq docs: needs {' and '.join(missing)}, which come with"
            ' pip install "phoq[docs]"'
        )
    from .docs import build

    out = Path(args.output)
    if code := build(out):
        sys.exit(code)
    index = out / "index.html"
    print(f"wrote {index}")
    if args.open:
        webbrowser.open(index.resolve().as_uri())


def _protocol_options(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--protocol",
        metavar="NAME",
        help=(
            "protocol package with PARTIES and build(): a path, a directory under"
            " ./examples (mpqkd), or a module"
        ),
    )
    p.add_argument(
        "--party",
        action="append",
        default=[],
        metavar="FILE.py",
        help="a file defining a Party subclass (repeatable)",
    )


def _run_options(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
    """phoq run's own options: one acquisition, a protocol, or analysis tasks."""
    p.add_argument(
        "-i",
        "--instrument",
        action="append",
        default=[],
        help="only acquire these instruments (acquires a script's setup once)",
    )
    p.add_argument("--seed", type=int, default=None)
    p.add_argument(
        "--plot",
        metavar="PNG",
        help="save the oscilloscope traces as an image (acquires a script's setup once)",
    )
    p.add_argument(
        "--analysis",
        action="append",
        default=[],
        metavar="SCRIPT.py",
        help="run the @task functions of this script on the counter batches",
    )
    _protocol_options(p)
    p.add_argument(
        "--blocks",
        "--batches",
        dest="blocks",
        type=int,
        default=None,
        help="blocks of pulses to run (10)",
    )
    p.add_argument("--block-period", **BLOCK_PERIOD)
    return p


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        prog="phoq",
        description=(
            "phoq — headless photonics & quantum-communication lab with an optional 3D"
            " visualizer."
        ),
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--presets",
        action="append",
        default=[],
        metavar="DIR",
        help=(
            "directory of part presets (.toml, searched recursively); repeatable, also"
            " $PHOQ_PRESETS"
        ),
    )

    p = sub.add_parser(
        "run",
        parents=[common],
        help="run a script as python does, a protocol's parties, or a setup once",
        description=(
            'A script with an `if __name__ == "__main__":` block runs as `python FILE'
            " ARGS` would, ARGS going to the script. A package directory that defines"
            " PARTIES runs its protocol. Any other setup is acquired once and its"
            " measurements printed. phoq's own options go before FILE; after a setup"
            " that is no script they may follow it."
        ),
    )
    _run_options(p)
    p.add_argument(
        "file",
        nargs="?",
        help=(
            "a script, a .py defining `setup` or `build()`, a .json, or a package"
            " directory such as examples/mpqkd; optional with --protocol"
        ),
    )
    p.add_argument(
        "args",
        nargs=argparse.REMAINDER,
        metavar="ARGS",
        help="the script's own arguments (after a setup: the options above)",
    )
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser(
        "serve", parents=[common], help="serve a setup to the 3D virtual lab"
    )
    p.add_argument(
        "file",
        nargs="?",
        help=(
            "setup: a .py, a .json or a package directory (one that defines PARTIES"
            " starts its protocol, as with --protocol); omit for an empty table"
        ),
    )
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument(
        "--save",
        metavar="JSON",
        help="autosave edits here (default: next to the setup file)",
    )
    p.add_argument("--no-save", action="store_true", help="don't write edits to disk")
    p.add_argument(
        "--web",
        metavar="DIR",
        help="virtual lab directory (default: the one shipped in the package)",
    )
    p.add_argument("--seed", type=int, default=None)
    p.add_argument(
        "--analysis",
        action="append",
        default=[],
        metavar="SCRIPT.py",
        help="run the @task functions of this script alongside, each with a console",
    )
    _protocol_options(p)
    p.add_argument("--block-period", **BLOCK_PERIOD)
    p.add_argument("--open", action="store_true", help="open the browser")
    p.set_defaults(fn=cmd_serve)

    p = sub.add_parser(
        "export",
        parents=[common],
        help=(
            "convert a setup to JSON or Python, list its parts (--format bom) or draw"
            " it (--format schematic)"
        ),
    )
    p.add_argument(
        "file",
        nargs="?",
        help=(
            "setup: a .py, a .json or a package directory such as examples/mpqkd;"
            " optional with --protocol"
        ),
    )
    p.add_argument(
        "--format",
        choices=("json", "python", "bom", "schematic"),
        default="python",
        help=(
            "python (default), json, bom: a bill of materials in Markdown, or"
            " schematic: a 2D drawing in SVG, with a frame for each party of a protocol"
        ),
    )
    _protocol_options(p)
    p.add_argument("-o", "--output", help="write to this file instead of printing")
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser(
        "catalog",
        parents=[common],
        help="list component types, ports, parameters and presets",
    )
    p.set_defaults(fn=cmd_catalog)

    p = sub.add_parser(
        "presets",
        parents=[common],
        help=(
            "list part presets, or show one with its provenance (phoq presets"
            " exail/mx-ln-10)"
        ),
    )
    p.add_argument("id", nargs="?", help="a preset id to show in full")
    p.add_argument(
        "--type", metavar="CLASS", help="only presets for this component class"
    )
    p.add_argument("--vendor")
    p.add_argument(
        "--search", metavar="TEXT", help="match id, title, part number, tags"
    )
    p.add_argument(
        "--no-generic",
        action="store_true",
        help="hide the generic (class default) presets",
    )
    p.add_argument("--paths", action="store_true", help="print the preset search path")
    p.set_defaults(fn=cmd_presets)

    p = sub.add_parser(
        "docs",
        help="build the API reference from the docstrings, as HTML pages (Sphinx)",
    )
    p.add_argument(
        "-o",
        "--output",
        default="build/docs",
        metavar="DIR",
        help="directory to write the pages into (default: build/docs)",
    )
    p.add_argument("--open", action="store_true", help="open the browser")
    p.set_defaults(fn=cmd_docs)

    args = ap.parse_args(argv)
    if getattr(args, "presets", None):
        from . import presets

        for d in args.presets:
            presets.add_path(d)
    args.fn(args)


if __name__ == "__main__":
    main()
