"""The dead-module finder must count every kind of reference, not just top-level imports."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "find_unreferenced_modules.py"
spec = importlib.util.spec_from_file_location("find_unreferenced_modules", SCRIPT)
finder = importlib.util.module_from_spec(spec)
sys.modules["find_unreferenced_modules"] = finder
spec.loader.exec_module(finder)


def _w(root: Path, rel: str, text: str = "") -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _build(tmp_path: Path) -> dict:
    r = tmp_path
    _w(r, "pkg/__init__.py")
    _w(r, "pkg/main.py", "def go():\n    from .lazy import f\n    return f\n"
                         "def go2():\n    from pkg import sub_mod\n    return sub_mod\n"
                         "def go3():\n    import importlib\n    return importlib.import_module('pkg.by_importlib')\n"
                         "JOBS = {'a': 'pkg.job_mod:run'}\nfrom pkg import sub_user\n"
                         "import pkg.sub.deep\n")
    _w(r, "pkg/lazy.py", "x = 1\n")
    _w(r, "pkg/sub_mod.py")
    _w(r, "pkg/by_importlib.py")
    _w(r, "pkg/job_mod.py")
    _w(r, "pkg/sub/__init__.py")
    _w(r, "pkg/sub/deep.py")
    _w(r, "pkg/launched.py")
    _w(r, "pkg/spawned.py", "if __name__ == '__main__':\n    pass\n")
    _w(r, "pkg/sub_user.py", "from pathlib import Path\nW = Path(__file__).with_name('spawned.py')\n")
    _w(r, "pkg/test_only_mod.py")
    _w(r, "pkg/dead_head.py", "from pkg import dead_tail\n")
    _w(r, "pkg/dead_tail.py")
    _w(r, "pkg/orphan.py")
    _w(r, "pkg/tc_only.py")
    _w(r, "pkg/typed.py", "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from pkg import tc_only\n")
    _w(r, "pkg/self_ref.py", "import pkg.self_ref\n")
    _w(r, "pkg/docstring_mention.py")
    _w(r, "pkg/docs.py", '"""See pkg.docstring_mention for details."""\n')
    _w(r, "deployment/x.service", "[Service]\nExecStart=/usr/bin/python -m pkg.launched\n")
    _w(r, "tests/test_x.py", "from pkg.test_only_mod import y\n")
    # main and docs/typed need to be reachable; main is an entry point, typed is imported by nobody -> becomes orphan-ish
    return finder.analyse(r, packages=("pkg",), entry_modules=("pkg.main",), entry_packages=())


def test_all_reference_kinds(tmp_path):
    res = _build(tmp_path)
    cat = {m: v["category"] for m, v in res.items()}
    assert cat["pkg.lazy"] == "alive"                    # relative import inside a function
    assert cat["pkg.sub_mod"] == "alive"                 # from pkg import submodule
    assert cat["pkg.by_importlib"] == "alive"            # importlib.import_module("...")
    assert cat["pkg.job_mod"] == "alive"                 # "pkg.job_mod:run" string
    assert cat["pkg.sub.deep"] == "alive" and cat["pkg.sub"] == "alive"   # parent package marked
    assert cat["pkg.launched"] == "alive"                # systemd unit, python -m
    assert res["pkg.launched"]["prod_referrers"] == ["deployment/x.service"]


def test_filename_string_spawn_counts(tmp_path):
    res = _build(tmp_path)
    assert res["pkg.spawned"]["category"] == "alive"            # started by path from a sibling: with_name("spawned.py")
    assert res["pkg.spawned"]["has_main_block"] is True


def test_test_only_and_unreferenced(tmp_path):
    res = _build(tmp_path)
    assert res["pkg.test_only_mod"]["category"] == "test_only"
    assert res["pkg.orphan"]["category"] == "unreferenced"
    assert res["pkg.self_ref"]["category"] == "unreferenced"            # self-reference does not count
    assert res["pkg.docstring_mention"]["category"] == "unreferenced"   # a docstring mention is not a reference


def test_transitively_dead_chain(tmp_path):
    res = _build(tmp_path)
    assert res["pkg.dead_head"]["category"] == "unreferenced"
    assert res["pkg.dead_tail"]["category"] == "transitive_dead"        # only the dead head uses it


def test_type_checking_reported_separately(tmp_path):
    res = _build(tmp_path)
    assert res["pkg.tc_only"]["category"] == "type_checking_only"


def test_json_cli(tmp_path, capsys):
    _build(tmp_path)
    import json
    # the CLI is wired to the default packages; here only check the JSON shape via analyse output serialisation
    out = finder.analyse(tmp_path, packages=("pkg",), entry_modules=("pkg.main",), entry_packages=())
    data = json.loads(json.dumps(list(out.values()), ensure_ascii=False))
    assert {"module", "category", "lines", "prod_referrers", "test_referrers"} <= set(data[0])
