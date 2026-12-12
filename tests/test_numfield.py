"""The lab's number boxes (``src/phoq/web/js/numfield.js``): how a box reads typed text,
shows a value with the unit beside it and refuses one outside the setting's limits. The
code runs in the browser, so ``tests/js/numfield.test.mjs`` checks it under Node.js; the
test is skipped where Node.js 18 or newer is not installed."""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent / "js" / "numfield.test.mjs"
"""The Node.js script with the checks."""

NODE = shutil.which("node")
"""The Node.js executable on the PATH, or None."""


def _node_major() -> int:
    """Node.js's major version, 0 if it can't be read. The script needs 18, for
    ``Array.prototype.findLast``."""
    try:
        out = subprocess.run(
            [NODE, "--version"], capture_output=True, text=True, timeout=30
        )
        return int(out.stdout.strip().lstrip("v").split(".")[0])
    except OSError, ValueError, subprocess.SubprocessError:
        return 0


@pytest.mark.skipif(
    NODE is None or _node_major() < 18, reason="needs Node.js 18 or newer"
)
def test_number_boxes_read_show_and_refuse_values():
    run = subprocess.run(
        [NODE, str(SCRIPT)], capture_output=True, text=True, timeout=120
    )
    assert run.returncode == 0, run.stdout + run.stderr
