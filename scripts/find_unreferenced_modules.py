#!/usr/bin/env python3
"""Find Python modules that nothing really refers to.  Read-only: it lists, it never deletes.

A plain "grep the import line" misses most real uses here, because many imports sit INSIDE functions, and some modules are started by
name (``-m app.x``, ``"app.memory_review:run"``, ``uvicorn app.main:app``, ``python scripts/x.py``).  This tool counts every kind:

* ``import`` / ``from ... import`` at any depth (module level, in functions, classes, try/except, ``if TYPE_CHECKING``), relative imports
  resolved against the package, ``from pkg import name`` where ``name`` is a submodule;
* ``importlib.import_module("a.b")`` and ``__import__("a.b")`` with literal strings;
* any string literal (docstrings excluded) that contains a dotted module path such as ``app.x.y`` or ``app.x:func``, or a path ``scripts/x.py``,
  or a bare file name ``x.py`` that names a sibling module (``Path(__file__).with_name("x.py")`` starting a subprocess);
* launchers that are not Python: systemd units, shell scripts, timers, pyproject, CI workflows, Dockerfiles, compose files, README run lines.

Categories (a module is judged by who refers to it, self-references never count):
  alive            referred to from production code or a launcher, and reachable from an entry point
  test_only        referred to only from tests/
  unreferenced     referred to by nothing at all
  transitive_dead  referred to by production code, but only by modules that are themselves dead (not reachable from any entry point)
  type_checking_only  referred to only inside ``if TYPE_CHECKING:`` (never at run time) and possibly tests

Usage (from the repo root):  python scripts/find_unreferenced_modules.py [--json]
Stdlib only.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

DEFAULT_PACKAGES = ("app", "sentinel", "ruler", "scripts")
DEFAULT_ENTRY_MODULES = ("app.main", "sentinel.main", "ruler.run")
DEFAULT_ENTRY_PACKAGES = ("scripts",)          # every script is run by path, so each one is an entry point
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "data", "exports", "dist", "build",
             ".local", "frontend", "docs", "dev-notes"}
LAUNCHER_SUFFIXES = {".service", ".timer", ".sh", ".yml", ".yaml", ".toml", ".cfg", ".plist", ".socket"}
LAUNCHER_NAMES = ("Makefile", "Dockerfile", "docker-compose")
CATEGORIES = ("alive", "test_only", "unreferenced", "transitive_dead", "type_checking_only")


def _skip_dir(name: str) -> bool:
    return name in SKIP_DIRS or name.startswith(".venv") or name.endswith(".egg-info")


def iter_files(root: Path):
    """Yield every file under root, pruning vendored and generated directories (hidden dirs such as .github and .claude are kept)."""
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            entries = sorted(d.iterdir())
        except OSError:
            continue
        for p in entries:
            if p.is_dir():
                if not _skip_dir(p.name):
                    stack.append(p)
            elif p.is_file():
                yield p


def discover(root: Path, packages) -> dict[str, Path]:
    """Map dotted module name -> file for every .py under the package roots (``pkg/__init__.py`` is named ``pkg``)."""
    mods: dict[str, Path] = {}
    for pkg in packages:
        base = root / pkg
        if not base.is_dir():
            continue
        for f in sorted(base.rglob("*.py")):
            if "__pycache__" in f.parts:
                continue
            rel = f.relative_to(root).with_suffix("")
            parts = list(rel.parts)
            if parts[-1] == "__init__":
                parts = parts[:-1]
            mods[".".join(parts)] = f
    return mods


def _parents(name: str):
    parts = name.split(".")
    return [".".join(parts[:i]) for i in range(1, len(parts))]


def _is_tc(test: ast.expr) -> bool:
    return (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")


class _Collector(ast.NodeVisitor):
    """Collect (kind, dotted-or-relative target info, lineno, under_type_checking) from one file."""

    def __init__(self):
        self.imports: list[tuple[str, int, int, str | None, list[str], bool]] = []   # (kind, level, lineno, module, names, tc)
        self.calls: list[tuple[str, int, bool]] = []                                  # (literal, lineno, tc) for import_module/__import__
        self.strings: list[tuple[str, int, bool]] = []
        self._tc = 0
        self.has_main = False
        self._doc_ids: set[int] = set()

    def visit_Module(self, node):
        self._note_doc(node)
        self.generic_visit(node)

    def _note_doc(self, node):
        body = getattr(node, "body", None)
        if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
            self._doc_ids.add(id(body[0].value))

    def visit_ClassDef(self, node):
        self._note_doc(node)
        self.generic_visit(node)

    def visit_FunctionDef(self, node):
        self._note_doc(node)
        self.generic_visit(node)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_If(self, node):
        t = node.test
        if (isinstance(t, ast.Compare) and isinstance(t.left, ast.Name) and t.left.id == "__name__" and t.comparators
                and isinstance(t.comparators[0], ast.Constant) and t.comparators[0].value == "__main__"):
            self.has_main = True
        if _is_tc(node.test):
            self._tc += 1
            for child in node.body:
                self.visit(child)
            self._tc -= 1
            for child in node.orelse:
                self.visit(child)
        else:
            self.generic_visit(node)

    def visit_Import(self, node):
        for a in node.names:
            self.imports.append(("import", 0, node.lineno, a.name, [], bool(self._tc)))

    def visit_ImportFrom(self, node):
        self.imports.append(("from", node.level or 0, node.lineno, node.module, [a.name for a in node.names], bool(self._tc)))

    def visit_Call(self, node):
        fn = node.func
        name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
        if name in ("import_module", "__import__") and node.args:
            a0 = node.args[0]
            if isinstance(a0, ast.Constant) and isinstance(a0.value, str):
                self.calls.append((a0.value, node.lineno, bool(self._tc)))
        self.generic_visit(node)

    def visit_Constant(self, node):
        if isinstance(node.value, str) and id(node) not in self._doc_ids:
            self.strings.append((node.value, node.lineno, bool(self._tc)))


class Index:
    def __init__(self, root: Path, packages, entry_modules, entry_packages):
        self.root = root
        self.packages = tuple(packages)
        self.modules = discover(root, packages)
        self.entry_modules = set(entry_modules)
        self.entry_packages = tuple(entry_packages)
        alt = "|".join(re.escape(p) for p in self.packages)
        self.dotted_re = re.compile(rf"(?<![\w./])(?:{alt})(?:\.[A-Za-z_]\w*)+")
        self.path_re = re.compile(rf"(?<![\w])((?:{alt})(?:/[\w\-]+)*)/([\w]+)\.py")
        # who: (referrer_id, group)  group in {"prod", "test"}; referrer_id is a module name, a test file, or a launcher file
        self.refs: dict[str, list[dict]] = defaultdict(list)
        self.root_refs: set[str] = set()                    # modules named by a launcher / non-module file
        self.edges: dict[str, set[str]] = defaultdict(set)  # module -> modules it reaches at run time (type-checking edges excluded)
        self.has_main: set[str] = set()
        self._dir_has_init = {p: (root / p / "__init__.py").exists() for p in self.packages}

    # -- name resolution -------------------------------------------------------------------------------------------------------
    def _longest_known(self, dotted: str) -> str | None:
        parts = dotted.split(".")
        for i in range(len(parts), 0, -1):
            cand = ".".join(parts[:i])
            if cand in self.modules:
                return cand
        return None

    def _targets_of_dotted(self, dotted: str) -> list[str]:
        """A dotted name refers to its longest known module prefix, and (by Python's import machinery) to every parent package of it."""
        hit = self._longest_known(dotted)
        if not hit:
            return []
        return [hit] + [p for p in _parents(hit) if p in self.modules]

    # -- recording -------------------------------------------------------------------------------------------------------------
    def _add(self, target: str, referrer: str, group: str, kind: str, where: str, tc: bool, implicit: bool = False):
        if referrer == target:
            return
        if implicit and (referrer == target or referrer.startswith(target + ".")):
            return            # a child importing its own parent package is not a use of the package
        self.refs[target].append({"from": referrer, "group": group, "kind": kind, "where": where, "type_checking": tc})
        if group == "prod" and not tc:
            if referrer in self.modules:
                self.edges[referrer].add(target)
            else:
                self.root_refs.add(target)      # a non-module production file (hook, tool) uses it: treat as an entry

    def _record_dotted(self, dotted: str, referrer: str, group: str, kind: str, where: str, tc: bool):
        targets = self._targets_of_dotted(dotted)
        if not targets:
            return
        self._add(targets[0], referrer, group, kind, where, tc)
        for p in targets[1:]:
            self._add(p, referrer, group, kind + "(parent)", where, tc, implicit=True)

    # -- python files ----------------------------------------------------------------------------------------------------------
    def _current_package(self, modname: str, path: Path) -> str:
        return modname if path.name == "__init__.py" else modname.rpartition(".")[0]

    def scan_python(self, path: Path, modname: str | None, group: str):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=str(path))
        except SyntaxError:
            return
        rel = path.relative_to(self.root).as_posix()
        referrer = modname if modname else rel
        c = _Collector()
        c.visit(tree)
        if modname and c.has_main:
            self.has_main.add(modname)
        pkg = self._current_package(modname, path) if modname else ""
        top = modname.split(".")[0] if modname else ""
        for kind, level, lineno, module, names, tc in c.imports:
            where = f"{rel}:{lineno}"
            if kind == "import":
                self._record_dotted(self._bare_to_script(module, top, modname), referrer, group, "import", where, tc)
                continue
            if level:
                parts = pkg.split(".") if pkg else []
                up = level - 1
                if up > len(parts):
                    continue
                base = ".".join(parts[: len(parts) - up] if up else parts)
                full = ".".join(x for x in (base, module) if x)
            else:
                full = self._bare_to_script(module or "", top, modname)
            if not full:
                continue
            self._record_dotted(full, referrer, group, "from-import", where, tc)
            for n in names:
                if n == "*":
                    continue
                sub = f"{full}.{n}"
                if sub in self.modules:
                    self._record_dotted(sub, referrer, group, "from-import-submodule", where, tc)
        for lit, lineno, tc in c.calls:
            where = f"{rel}:{lineno}"
            full = lit
            if lit.startswith(".") and pkg:
                lvl = len(lit) - len(lit.lstrip("."))
                parts = pkg.split(".")
                base = ".".join(parts[: len(parts) - (lvl - 1)] if lvl > 1 else parts)
                full = ".".join(x for x in (base, lit.lstrip(".")) if x)
            self._record_dotted(self._bare_to_script(full, top, modname), referrer, group, "import_module", where, tc)
        for s, lineno, tc in c.strings:
            if len(s) > 4000:
                continue
            where = f"{rel}:{lineno}"
            for m in self.dotted_re.finditer(s):
                self._record_dotted(m.group(0), referrer, group, "string", where, tc)
            for m in self.path_re.finditer(s):
                self._record_path(m, referrer, group, "string-path", where, tc)
            if modname and re.fullmatch(r"\w+\.py", s):
                sib = ".".join(x for x in (pkg, s[:-3]) if x)
                if sib in self.modules:
                    self._record_dotted(sib, referrer, group, "filename-string", where, tc)

    def _bare_to_script(self, dotted: str, top: str, modname: str | None) -> str:
        """Inside a directory of loose scripts (no __init__.py), ``import sibling`` finds the sibling because the directory is on sys.path."""
        if not dotted or not modname or top not in self._dir_has_init or self._dir_has_init[top]:
            return dotted
        first = dotted.split(".")[0]
        if first in self.packages:
            return dotted
        cand = f"{top}.{dotted}"
        return cand if self._longest_known(cand) else dotted

    def _record_path(self, m, referrer, group, kind, where, tc):
        dotted = (m.group(1) + "/" + m.group(2)).replace("/", ".")
        self._record_dotted(dotted, referrer, group, kind, where, tc)

    # -- launchers -------------------------------------------------------------------------------------------------------------
    def scan_launcher(self, path: Path, group: str):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return
        rel = path.relative_to(self.root).as_posix()
        for lineno, line in enumerate(text.splitlines(), 1):
            for m in self.dotted_re.finditer(line):
                self._record_launch(m.group(0), rel, group, f"{rel}:{lineno}")
            for m in self.path_re.finditer(line):
                self._record_launch((m.group(1) + "/" + m.group(2)).replace("/", "."), rel, group, f"{rel}:{lineno}")

    def _record_launch(self, dotted: str, rel: str, group: str, where: str):
        targets = self._targets_of_dotted(dotted)
        if not targets:
            return
        self._add(targets[0], rel, group, "launcher", where, False)
        for p in targets[1:]:
            self._add(p, rel, group, "launcher(parent)", where, False, implicit=True)
        if group == "prod":
            self.root_refs.add(targets[0])

    # -- whole repo ------------------------------------------------------------------------------------------------------------
    def scan_repo(self):
        by_path = {p: m for m, p in self.modules.items()}
        for f in iter_files(self.root):
            rel_parts = f.relative_to(self.root).parts
            group = "test" if rel_parts[0] == "tests" else "prod"
            if f.suffix == ".py":
                self.scan_python(f, by_path.get(f), group)
            elif f.suffix in LAUNCHER_SUFFIXES or f.name.startswith(LAUNCHER_NAMES) or f.name.lower().startswith("readme"):
                self.scan_launcher(f, group)

    def entry_points(self) -> set[str]:
        out = {m for m in self.entry_modules if m in self.modules}
        for m in self.modules:
            if m.split(".")[0] in self.entry_packages and m not in self.entry_packages:
                out.add(m)
        return out | self.root_refs

    def reachable(self) -> set[str]:
        seen: set[str] = set()
        stack = list(self.entry_points())
        while stack:
            m = stack.pop()
            if m in seen:
                continue
            seen.add(m)
            for p in _parents(m):
                if p in self.modules and p not in seen:
                    stack.append(p)
            stack.extend(t for t in self.edges.get(m, ()) if t not in seen)
        return seen

    def classify(self) -> dict[str, dict]:
        reach = self.reachable()
        entries = self.entry_points()
        result: dict[str, dict] = {}
        for m, path in sorted(self.modules.items()):
            refs = self.refs.get(m, [])
            prod = [r for r in refs if r["group"] == "prod" and not r["type_checking"]]
            tests = [r for r in refs if r["group"] == "test"]
            tc = [r for r in refs if r["group"] == "prod" and r["type_checking"]]
            if m in reach or m in entries:
                cat = "alive"
            elif prod:
                cat = "transitive_dead"
            elif tests:
                cat = "test_only"
            elif tc:
                cat = "type_checking_only"
            else:
                cat = "unreferenced"
            result[m] = {
                "module": m, "category": cat, "path": path.relative_to(self.root).as_posix(),
                "lines": len(path.read_text(encoding="utf-8", errors="replace").splitlines()),
                "entry_point": m in entries,
                "has_main_block": m in self.has_main,
                "prod_referrers": sorted({r["from"] for r in prod}),
                "test_referrers": sorted({r["from"] for r in tests}),
                "type_checking_referrers": sorted({r["from"] for r in tc}),
                "evidence": [f'{r["where"]} ({r["kind"]})' for r in (prod + tests + tc)[:6]],
            }
        return result


def analyse(root, packages=DEFAULT_PACKAGES, entry_modules=DEFAULT_ENTRY_MODULES, entry_packages=DEFAULT_ENTRY_PACKAGES) -> dict[str, dict]:
    idx = Index(Path(root), packages, entry_modules, entry_packages)
    idx.scan_repo()
    return idx.classify()


def _print_table(result: dict[str, dict]) -> None:
    counts = {c: sum(1 for v in result.values() if v["category"] == c) for c in CATEGORIES}
    print(f"modules scanned: {len(result)}   " + "   ".join(f"{c}={n}" for c, n in counts.items()))
    for cat in CATEGORIES[1:]:
        rows = [v for v in result.values() if v["category"] == cat]
        print(f"\n== {cat} ({len(rows)}) ==")
        if not rows:
            continue
        w = max(len(r["module"]) for r in rows)
        for r in rows:
            who = r["prod_referrers"] or r["test_referrers"] or r["type_checking_referrers"]
            shown = ", ".join(who[:3]) + (f" (+{len(who) - 3})" if len(who) > 3 else "")
            cli = "  [has __main__ block]" if r["has_main_block"] else ""
            print(f'{r["module"].ljust(w)}  {str(r["lines"]).rjust(5)} lines  {shown}{cli}')


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--json", action="store_true", help="print machine-readable JSON")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[1]), help="repo root (default: this script's repo)")
    args = ap.parse_args(argv)
    result = analyse(args.root)
    if args.json:
        json.dump({"counts": {c: sum(1 for v in result.values() if v["category"] == c) for c in CATEGORIES}, "modules": list(result.values())},
                  sys.stdout, ensure_ascii=False, indent=2)
        print()
    else:
        _print_table(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
