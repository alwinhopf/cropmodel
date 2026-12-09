"""Package sources must import on the oldest Python their pyproject declares.

CI runs Python 3.11 only, so syntax or runtime-evaluated annotations newer than a
package's ``requires-python`` floor (e.g. ``X | None`` without postponed
annotations on 3.9) would otherwise ship unnoticed.
"""
import ast
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

# (pyproject, source files) for every distributable Python package in the repo.
PACKAGES = {
    "cropmodel_data": (REPO / "packages/cropmodel_data/pyproject.toml",
                       lambda: (REPO / "packages/cropmodel_data/python").rglob("*.py")),
    "cropmodel_runtime": (REPO / "packages/cropmodel_runtime/pyproject.toml",
                          lambda: (REPO / "packages/cropmodel_runtime/python").rglob("*.py")),
    "cropmodel_calibration": (REPO / "packages/cropmodel_calibration/pyproject.toml",
                              lambda: (REPO / "packages/cropmodel_calibration/python").rglob("*.py")),
    # package-dir = "." : only the top-level modules are packaged.
    "cropmodel_cloud": (REPO / "workflows/cloud/pyproject.toml",
                        lambda: (REPO / "workflows/cloud").glob("*.py")),
}


def _floor(pyproject: Path) -> tuple:
    match = re.search(r'^requires-python\s*=\s*">=\s*(\d+)\.(\d+)', pyproject.read_text(encoding="utf-8"), re.M)
    assert match, f"{pyproject} declares no requires-python floor"
    return int(match.group(1)), int(match.group(2))


def _has_union(node) -> bool:
    return node is not None and any(isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr) for n in ast.walk(node))


def _runtime_annotations(tree: ast.Module):
    """Annotations Python evaluates at definition time (no postponed evaluation)."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for arg in args.posonlyargs + args.args + args.kwonlyargs + [args.vararg, args.kwarg]:
                if arg is not None and arg.annotation is not None:
                    yield node.lineno, arg.annotation
            if node.returns is not None:
                yield node.lineno, node.returns
    # Module- and class-level variable annotations are evaluated too; function-local ones are not.
    scopes = [tree.body] + [n.body for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
    for body in scopes:
        for stmt in body:
            if isinstance(stmt, ast.AnnAssign):
                yield stmt.lineno, stmt.annotation


def _problems(path: Path, floor: tuple):
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source, filename=str(path), feature_version=floor)
    except SyntaxError as exc:
        return [f"{path.relative_to(REPO)}:{exc.lineno}: syntax newer than Python {floor[0]}.{floor[1]}: {exc.msg}"]
    if floor >= (3, 10):
        return []
    found = []
    postponed = any(isinstance(n, ast.ImportFrom) and n.module == "__future__"
                    and any(a.name == "annotations" for a in n.names) for n in tree.body)
    if not postponed:
        found += [f"{path.relative_to(REPO)}:{line}: `X | Y` annotation needs Python 3.10 "
                  "(add `from __future__ import annotations`)"
                  for line, ann in _runtime_annotations(tree) if _has_union(ann)]
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", None)
        if name == "isinstance" and len(node.args) == 2 and _has_union(node.args[1]):
            found.append(f"{path.relative_to(REPO)}:{node.lineno}: isinstance(x, A | B) needs Python 3.10")
        if name == "zip" and any(k.arg == "strict" for k in node.keywords):
            found.append(f"{path.relative_to(REPO)}:{node.lineno}: zip(strict=...) needs Python 3.10")
    return found


@pytest.mark.parametrize("package", sorted(PACKAGES))
def test_sources_respect_requires_python_floor(package):
    pyproject, sources = PACKAGES[package]
    floor = _floor(pyproject)
    files = sorted(p for p in sources() if "tests" not in p.relative_to(pyproject.parent).parts)
    assert files, f"no sources found for {package}"
    problems = [msg for path in files for msg in _problems(path, floor)]
    assert not problems, "\n".join(problems)


def test_floor_check_detects_runtime_union_annotation(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("def f(x: int | None) -> None:\n    return None\n", encoding="utf-8")
    good = tmp_path / "good.py"
    good.write_text("from __future__ import annotations\n\ndef f(x: int | None) -> None:\n    return None\n",
                    encoding="utf-8")
    global REPO
    saved, REPO = REPO, tmp_path
    try:
        assert _problems(bad, (3, 9)) and not _problems(good, (3, 9))
        assert not _problems(bad, (3, 10))
    finally:
        REPO = saved
