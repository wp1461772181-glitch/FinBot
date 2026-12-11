"""Guards for the 12-11 box slimming: the API loads without the offline forecast stack; release.sh refuses KEEP_OLD < 1."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_loading_the_api_does_not_load_the_offline_forecast_stack():
    # sklearn / scipy / joblib cost about 110 MB on the box; only the retired forecast endpoints need them.
    code = (
        "import sys, app.main; "
        "print(','.join(m for m in ('sklearn', 'scipy', 'joblib') if m in sys.modules))"
    )
    r = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True, text=True, timeout=180,
    )
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.strip().splitlines()[-1:] in ([], [""]), r.stdout


@pytest.mark.parametrize("value", ["0", "00", "000", "-1", "x", "3;rm"])
def test_release_refuses_a_keep_old_below_one_before_touching_anything(tmp_path, value):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    for name in ("git", "ssh"):
        fake = bin_dir / name
        fake.write_text(f'#!/bin/sh\necho "{name} $*" >> "{calls}"\n', encoding="utf-8")
        fake.chmod(0o755)
    r = subprocess.run(
        ["bash", str(ROOT / "deployment" / "heibao" / "release.sh")],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "KEEP_OLD": value},
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 1
    assert "KEEP_OLD must be a whole number of at least 1" in r.stderr
    assert not calls.exists()  # neither git nor ssh was run
