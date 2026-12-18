"""phoq docs: the API reference that Sphinx builds from the docstrings. The tests share
one strict build, which reports every reference it cannot resolve."""

import contextlib
import html
import io
import pkgutil
import re
import sys

import pytest

pytest.importorskip("sphinx")
pytest.importorskip("furo")

import phoq
import phoq.__main__
from phoq import docs
from phoq.core import Component, Param


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    """The directory of built pages, and the lines Sphinx wrote to stderr."""
    out, log = tmp_path_factory.mktemp("docs"), io.StringIO()
    with contextlib.redirect_stderr(log):
        assert docs.build(out, nitpicky=True) == 0
    plain = re.sub(r"\x1b\[[\d;]*m", "", log.getvalue())
    return out, [line for line in plain.splitlines() if line.strip()]


def words(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", text)).split())


def test_every_docstring_parses_and_its_references_resolve(site):
    """Only the types in signatures that come from numpy, the standard library or
    another package stay unlinked. A block quote is an indented equation or example with
    no `::` before it: its lines run together."""
    out, log = site
    unlinked = (
        r"<unknown>:\d+: WARNING: py:class reference target not found:"
        r" (?!phoq\.)\w+\."
    )
    assert [line for line in log if not re.match(unlinked, line)] == []
    quotes = [p.name for p in out.glob("*.html") if "<blockquote" in p.read_text()]
    assert quotes == []


def test_every_public_name_links_to_the_module_that_defines_it(site):
    out, _ = site
    index = (out / "index.html").read_text()
    for name in phoq.__all__:
        home = getattr(getattr(phoq, name), "__module__", None)
        if home:
            assert f'href="{home}.html#{home}.{name}"' in index
            assert f'id="{home}.{name}"' in (out / f"{home}.html").read_text()
    for module in pkgutil.iter_modules(phoq.__path__):
        page = out / f"phoq.{module.name}.html"
        assert page.exists() is not module.name.startswith("_")


def test_a_component_describes_every_setting_it_takes(site):
    """Inherited ones too, from private bases as well, each from its own Param: not the
    Param class's docstring, and with no markup read into its text."""
    out, _ = site
    parts = [c for c in Component.registry.values() if c.__module__.startswith("phoq.")]
    assert len(parts) > 20
    for cls in parts:
        page = (out / f"{cls.__module__}.html").read_text()
        name = f"{cls.__module__}.{cls.__name__}"
        for key, p in cls.param_specs().items():
            entry = re.search(rf'id="{name}\.{key}">(.*?)</dd>', page, re.S)
            assert words(entry[1]).endswith(" ".join(docs._describe(p).split()))
        # a class constant is explained once, on Component
        assert f'id="{name}.category"' not in page
    core = (out / "phoq.core.html").read_text()
    assert 'id="phoq.core.Component.category"' in core


def test_a_settings_text_has_its_unit_default_and_limits():
    jitter = Param(
        5e-12,
        unit="s",
        label="Jitter",
        min=0.0,
        max=1e-6,
        display=("ps", 1e12),
        doc="Of every edge",
    )
    assert docs._describe(jitter) == (
        "Jitter [s]: default 5 ps, 0 ps to 1 µs. Of every edge."
    )
    shape = Param("sine", label="Shape", choices=("sine", "dc"))
    assert docs._describe(shape) == "Shape: one of 'sine', 'dc'."
    assert docs._describe(Param(1, label="Runs", min=1)) == "Runs: at least 1."
    assert docs._describe(Param(True, label="Output")) == "Output."


def test_what_python_writes_for_a_missing_docstring_is_left_out(site):
    out, _ = site
    assert "Alias for field number" not in (out / "phoq.core.html").read_text()
    engine = words((out / "phoq.engine.html").read_text())
    assert "paths: dict = ..." in engine and "<factory>" not in engine


def test_phoq_docs_writes_the_pages_and_passes_on_a_failure(
    tmp_path, monkeypatch, capsys
):
    built, opened = [], []
    monkeypatch.setattr(docs, "build", lambda out: built.append(out) or 0)
    monkeypatch.setattr(phoq.__main__.webbrowser, "open", opened.append)
    out = tmp_path / "site"
    phoq.__main__.main(["docs", "-o", str(out)])
    assert built == [out] and opened == []
    assert capsys.readouterr().out == f"wrote {out / 'index.html'}\n"
    phoq.__main__.main(["docs", "-o", str(out), "--open"])
    assert opened == [(out / "index.html").as_uri()]
    monkeypatch.setattr(docs, "build", lambda out: 2)
    with pytest.raises(SystemExit) as e:
        phoq.__main__.main(["docs", "-o", str(out)])
    assert e.value.code == 2


def test_phoq_docs_without_sphinx_says_what_to_install(monkeypatch):
    monkeypatch.setattr(phoq.__main__, "find_spec", lambda name: None)
    monkeypatch.delitem(sys.modules, "phoq.docs")
    with pytest.raises(SystemExit) as e:
        phoq.__main__.main(["docs"])
    assert 'pip install "phoq[docs]"' in e.value.code
    assert "phoq.docs" not in sys.modules  # Sphinx was never reached for
