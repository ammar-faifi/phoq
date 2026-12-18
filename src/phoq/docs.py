"""The API reference that ``phoq docs`` builds: every module's docstrings as HTML pages,
by Sphinx's autodoc.

The docstrings are reStructuredText: double backticks for code, Sphinx's roles for
references, and a docstring under each constant or attribute. There are no Sphinx files
to keep up to date, since the pages' sources are written here, one per module of the
package. A component's settings have no docstrings, so each is described from its
:class:`~phoq.core.Param`: label, unit, default, limits and ``doc``.

Sphinx and the furo theme come with ``pip install "phoq[docs]"``.
"""

from __future__ import annotations

import pkgutil
import sys
import tempfile
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path

from sphinx.application import Sphinx
from sphinx.ext import autosummary
from sphinx.util.rst import escape

import phoq

from .core import Component, Param
from .units import fmt_si

GUIDES = "https://github.com/ammar-faifi/phoq/blob/main/docs/README.md"
"""The guides that docstrings cite as docs/README.md, linked from the first page."""

# a one-line summary runs on past these, to the end of its sentence
autosummary.WELL_KNOWN_ABBREVIATIONS += ("Eq.", "Eqs.", "Fig.")


def build(out: Path, **config) -> int:
    """Write the pages into the directory ``out`` and return Sphinx's exit code, 0 when
    they were built. ``config`` adds to the Sphinx settings or replaces them."""
    names = [m.name for m in pkgutil.iter_modules(phoq.__path__)]
    modules = [f"phoq.{n}" for n in names if not n.startswith("_")]
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "src"
        src.mkdir()
        (src / "index.rst").write_text(_index(modules), encoding="utf-8")
        for name in modules:
            (src / f"{name}.rst").write_text(_page(name), encoding="utf-8")
        app = Sphinx(
            srcdir=src,
            confdir=None,
            outdir=out,
            doctreedir=Path(tmp) / "doctrees",
            buildername="html",
            confoverrides={
                "project": "phoq",
                "release": phoq.__version__,
                "extensions": [
                    "sphinx.ext.autodoc",
                    "sphinx.ext.autosummary",
                    "sphinx.ext.viewcode",
                ],
                "add_module_names": False,
                "autodoc_docstring_signature": False,
                "autosummary_generate": False,
                "maximum_signature_line_length": 88,
                "smartquotes": False,  # text as the docstrings have it
                "toc_object_entries_show_parents": "hide",
                "html_theme": "furo",
                "html_title": f"phoq {phoq.__version__}",
                "html_copy_source": False,
                "html_show_copyright": False,
                **config,
            },
            status=None,
            warning=sys.stderr,
        )
        app.connect("autodoc-process-docstring", _drop_filler)
        app.connect("autodoc-process-docstring", _add_settings)
        app.connect("autodoc-process-signature", _parsable)
        app.connect("autodoc-skip-member", _skip_member)
        app.connect("autodoc-process-bases", _public_bases)
        app.connect("missing-reference", _resolve)
        app.build(force_all=True)
    return app.statuscode


def _index(modules: list[str]) -> str:
    """The first page: the package's docstring, what ``from phoq import …`` gives, and
    the modules."""
    title = f"phoq {phoq.__version__}"
    public = sorted((n for n in phoq.__all__ if n[0] != "_"), key=str.lower)
    return "\n".join(
        [
            title,
            "=" * len(title),
            "",
            ".. automodule:: phoq",
            "",
            "The guides, from the concepts to each instrument's theory, are in"
            f" `docs/README.md <{GUIDES}>`_.",
            "",
            "Importable from phoq",
            "--------------------",
            "",
            ".. currentmodule:: None",  # so that the tables take full names
            "",
            ".. autosummary::",
            "   :nosignatures:",
            "",
            *(f"   ~phoq.{name}" for name in public),
            "",
            "Modules",
            "-------",
            "",
            ".. autosummary::",
            "",
            *(f"   {name}" for name in modules),
            "",
            ".. toctree::",
            "   :hidden:",
            "",
            *(f"   {name}" for name in modules),
            "",
        ]
    )


def _page(module: str) -> str:
    """A module's page: its docstring, then its members in source order. A class also
    lists what it inherits from private base classes, which have no entry of their own;
    its public bases are links."""
    objects = vars(import_module(module)).values()
    classes = [c for c in objects if isinstance(c, type) and c.__module__ == module]
    bases = {b.__name__ for c in classes for b in c.__mro__[1:]}
    public = sorted(name for name in bases if not name.startswith("_"))
    return "\n".join(
        [
            module,
            "=" * len(module),
            "",
            f".. automodule:: {module}",
            "   :members:",
            "   :undoc-members:",
            "   :show-inheritance:",
            f"   :inherited-members: {', '.join(public)}",
            "   :exclude-members: model_config",  # pydantic's
            "   :member-order: bysource",
            "",
        ]
    )


def _describe(p: Param) -> str:
    """A setting's text: ``Wavelength [m]: default 1550 nm, 400 nm to 1700 nm.``, then
    its ``doc``. The unit in brackets is the one Python takes."""

    def shown(value) -> str:
        text = p.format(value)
        return fmt_si(value, p.unit) if p.unit and "e+" in text else text

    facts = [f"default {shown(p.default)}"] if p.unit else []
    if p.choices:
        facts.append("one of " + ", ".join(repr(c) for c in p.choices))
    if p.min is not None and p.max is not None:
        facts.append(f"{shown(p.min)} to {shown(p.max)}")
    elif p.min is not None:
        facts.append(f"at least {shown(p.min)}")
    elif p.max is not None:
        facts.append(f"at most {shown(p.max)}")
    text = p.label + (f" [{p.unit}]" if p.unit else "")
    text += (f": {', '.join(facts)}" if facts else "") + "."
    return f"{text} {p.doc.rstrip('.')}." if p.doc else text


def _drop_filler(app, what, name, obj, options, lines: list[str]) -> None:
    """Drop what Python writes for a missing docstring: a dataclass's signature, and
    ``Alias for field number 0`` for a named tuple's field."""
    filler = f"{name.rpartition('.')[2]}(" if what == "class" else "Alias for field"
    if lines and lines[0].startswith(filler):
        lines.clear()


def _parsable(app, what, name, obj, options, signature, returns):
    """A default that a dataclass makes anew shows as ``...``, as in a stub file: Sphinx
    can't parse a signature that holds Python's own ``<factory>``."""
    if signature and "<factory>" in signature:
        return signature.replace("<factory>", "..."), returns
    return None


def _add_settings(app, what, name, obj, options, lines: list[str]) -> None:
    """After a class's docstring, an entry for each of its settings, everything its
    constructor takes: its own first, then the inherited ones."""
    if what != "class":
        return
    settings = {}
    for klass in obj.__mro__:
        for key, value in vars(klass).items():
            if isinstance(value, Param):
                settings.setdefault(key, value)
    for key, p in settings.items():
        lines += [
            "",
            f".. attribute:: {key}",
            f"   :type: {p.type}",
            f"   :value: {p.default!r}",
            "",
            f"   {escape(_describe(p))}",
        ]


def _skip_member(app, what, name, obj, skip, options) -> bool | None:
    """Leave out the settings, which :func:`_add_settings` describes, and a part's own
    values of the class constants (``category``, ``bom_params``, …) that
    :class:`~phoq.Component` explains."""
    if isinstance(obj, Param):
        return True
    if what == "class" and name in Component.__annotations__:
        where = app.env.temp_data  # the class being described
        owner = getattr(sys.modules[where["autodoc:module"]], where["autodoc:class"])
        if owner is not Component and issubclass(owner, Component):
            return True
    return None


def _public_bases(app, name, obj, options, bases: list[type]) -> None:
    """A class's nearest public bases, in place of the private ones."""

    def public(classes) -> Iterator[type]:
        for base in classes:
            if base.__name__.startswith("_"):
                yield from public(base.__bases__)
            elif base is not object:
                yield base

    bases[:] = dict.fromkeys(public(bases)) or [object]


def _resolve(app, env, node, contnode):
    """A reference to a name where it was imported, such as ``phoq.Fiber``, or ``Setup``
    in :mod:`phoq.runner`, leads to the module that defines it."""
    target = node["reftarget"]
    scope = None if target.startswith("phoq.") else node.get("py:module")
    first, _, rest = target.removeprefix("phoq.").partition(".")
    obj = getattr(sys.modules.get(scope or "phoq"), first, None)
    home = getattr(obj, "__module__", None) or ""
    if not home.startswith("phoq."):
        return None
    name = ".".join(filter(None, (home, obj.__qualname__, rest)))
    return env.domains["py"].resolve_xref(
        env, node["refdoc"], app.builder, node["reftype"], name, node, contnode
    )
