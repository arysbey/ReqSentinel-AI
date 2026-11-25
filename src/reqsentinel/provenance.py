"""Engine fingerprint: one SHA-256 over every file that can change what an analysis produces.

The analysis engine is everything under `src/reqsentinel/` (pipeline, prompts, rules, rubric, provider adapter, report
generation, CLI) except the local web interface (`src/reqsentinel/web/`), plus the dependency definitions
(`pyproject.toml`, `uv.lock`, `requirements.txt`). The fingerprint is recorded in the run passport when an analysis
starts. A release check can then prove that a later commit (one that only adds the generated report, slides or
documentation) still contains the exact engine that produced the report: the fingerprint of the current files must
be identical, and Git must show no change to any engine path between the analysis commit and HEAD.

Line endings are normalised (CRLF -> LF) before hashing so a checkout with other line-ending settings gives the same
value; any other byte difference changes the fingerprint. A symbolic link is hashed as its link text (it is not
followed), so a link pointing outside the tree cannot smuggle foreign content in or out of the fingerprint unnoticed.

A long-running process (the local web server) keeps the engine it imported at start. `loaded_engine_fingerprint()`
is taken once, when the engine is first imported, and the pipeline compares it with the files on disk when an
analysis starts: if they differ, the code in memory is not the code on disk and the passport says the state is
unknown, which the release check rejects.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

ENGINE_DIR = "src/reqsentinel/"
ENGINE_EXCLUDED = ("src/reqsentinel/web/",)
ENGINE_TOP_FILES = ("pyproject.toml", "uv.lock", "requirements.txt")
_SKIPPED_PARTS = ("__pycache__",)
_SKIPPED_SUFFIXES = (".pyc", ".pyo")


def is_engine_path(relative: str) -> bool:
    """True when a repository-relative path belongs to the analysis engine.

    Case-insensitive, because Windows and macOS checkouts are: `SRC/ReqSentinel/x.py` is the same file there.
    """
    path = relative.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    path = path.lower()
    if path in ENGINE_TOP_FILES:
        return True
    if not path.startswith(ENGINE_DIR) or any(path.startswith(prefix) for prefix in ENGINE_EXCLUDED):
        return False
    parts = path.split("/")
    return not any(part in _SKIPPED_PARTS for part in parts) and not path.endswith(_SKIPPED_SUFFIXES)


def project_root() -> Path | None:
    """The repository root of this source tree, or None when the package is installed elsewhere."""
    root = Path(__file__).resolve().parents[2]
    return root if (root / "pyproject.toml").is_file() and (root / ENGINE_DIR).is_dir() else None


def engine_files(root: Path) -> list[str]:
    """Sorted repository-relative paths of the engine files present under `root`."""
    found = [name for name in ENGINE_TOP_FILES if (root / name).is_file() or (root / name).is_symlink()]
    package = root / ENGINE_DIR
    if package.is_dir():
        for path in package.rglob("*"):
            if path.is_symlink() or path.is_file():
                relative = path.relative_to(root).as_posix()
                if is_engine_path(relative):
                    found.append(relative)
    return sorted(found)


def _content(path: Path) -> bytes:
    if path.is_symlink():
        return b"symlink:" + os.readlink(path).replace("\\", "/").encode("utf-8")
    return path.read_bytes().replace(b"\r\n", b"\n")


def engine_fingerprint(root: Path | None = None) -> str | None:
    """`sha256:<hex>` over the sorted (path, content digest) list of engine files; None outside a source tree."""
    root = root or project_root()
    if root is None:
        return None
    files = engine_files(root)
    if not files:
        return None
    digest = hashlib.sha256()
    for relative in files:
        content = _content(root / relative)
        digest.update(relative.encode("utf-8") + b"\0" + hashlib.sha256(content).hexdigest().encode("ascii") + b"\n")
    return "sha256:" + digest.hexdigest()


_UNSET = object()
_loaded: object = _UNSET


def loaded_engine_fingerprint() -> str | None:
    """The engine fingerprint as it was when this process first asked for it (the pipeline asks on import)."""
    global _loaded
    if _loaded is _UNSET:
        _loaded = engine_fingerprint()
    return _loaded  # type: ignore[return-value]
