"""Build a review bundle:  python tools/make_review_bundle.py [--report DIR ...] [--eval DIR ...] [--extra DIR ...]

The bundle is a ZIP with (1) the tracked files of the current commit, (2) the output of tools/verify.py,
(3) generated reports from the given directories (report.md / report.json only), (4) evaluation runs
(manifest, score and per-document predictions and reports; traces are left out) and (5) extras from directories
inside artifacts/ — screenshots, HTML/PDF exports, the benchmark summary (images, PDF, HTML, MD, JSON; never
traces). Binary extras are not text-scanned; every text file is. Earlier bundles are kept: the
file name carries the commit. It never contains the
environment file, the local Claude profile, organizer inputs, traces, caches or dependency directories, and it
is scanned for credential-shaped strings before it is kept.

Since stage 5Ж it also leaves out the held-out documents and their labels (`eval/heldout/`, `eval/labels/heldout/`)
and the per-document descriptions of the held-out set in `eval/README.md` (bundles before 5Ж contained them —
`eval/EXPOSURE.md`, item 5). The stage audit archive is built by `tools/make_audit_bundle.py`.
"""
from __future__ import annotations

import argparse
import importlib.util
import io
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "review-bundle"
FORBIDDEN_PARTS = (".claude-profile", "inputs", ".venv", ".cache", "node_modules", "__pycache__")
EXTRA_SUFFIXES = (".png", ".pdf", ".html", ".md", ".json")
EXTRA_MAX_BYTES = 8_000_000
TEXT_SUFFIXES = (".html", ".md", ".json", ".txt", ".py", ".ts", ".tsx", ".css", ".toml", ".lock", ".yml", ".yaml")
HELDOUT_PREFIXES = ("repository/eval/heldout/", "repository/eval/labels/heldout/")


def load_guard():
    spec = importlib.util.spec_from_file_location("project_guard", ROOT / ".claude" / "hooks" / "guard.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_audit_tool():
    spec = importlib.util.spec_from_file_location("audit_bundle", ROOT / "tools" / "make_audit_bundle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--report", type=Path, action="append", default=[], help="directory with a generated report.md / report.json")
    parser.add_argument("--eval", type=Path, action="append", default=[], help="evaluation run directory (artifacts/eval/...)")
    parser.add_argument("--extra", type=Path, action="append", default=[],
                        help="directory inside artifacts/ whose screenshots, exports and summaries are added "
                             f"({', '.join(EXTRA_SUFFIXES)}, up to {EXTRA_MAX_BYTES // 1_000_000} MB each)")
    args = parser.parse_args()

    commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain"], capture_output=True, text=True, check=True).stdout.strip()
    if dirty:
        print("Working tree has uncommitted changes; the bundle contains the committed state only.", file=sys.stderr)
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=zip", "--prefix=repository/", "HEAD"],
                             capture_output=True, check=True).stdout
    python = ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    verify = subprocess.run([str(python if python.exists() else sys.executable), str(ROOT / "tools" / "verify.py")],
                            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")

    OUT_DIR.mkdir(exist_ok=True)
    target = OUT_DIR / f"reqsentinel-review-{commit}.zip"
    guard = load_guard()
    entries: list[tuple[str, bytes]] = []
    with zipfile.ZipFile(io.BytesIO(archive)) as tracked:
        for info in tracked.infolist():
            if info.is_dir() or info.filename.startswith(HELDOUT_PREFIXES):
                continue
            data = tracked.read(info)
            if info.filename == "repository/eval/README.md":
                data = load_audit_tool().redact_eval_readme(data.decode("utf-8")).encode("utf-8")
            entries.append((info.filename, data))
    entries.append(("test-results/verify-output.txt",
                    f"commit: {commit}\nexit code: {verify.returncode}\n\n{verify.stdout}\n{verify.stderr}".encode()))
    for directory in args.report:
        directory = directory.resolve()
        if ROOT not in directory.parents:
            raise SystemExit(f"report directory must be inside the project: {directory}")
        for name in ("report.md", "report.json"):
            source = directory / name
            if source.is_file():
                entries.append((f"generated-reports/{directory.name}/{name}", source.read_bytes()))
    for directory in args.eval:
        directory = directory.resolve()
        if "heldout" in directory.name:
            raise SystemExit(f"held-out evaluation runs are not bundled (their scores name the labels): {directory.name}")
        if ROOT not in directory.parents:
            raise SystemExit(f"evaluation directory must be inside the project: {directory}")
        files = [directory / name for name in ("manifest.json", "score.md", "score.json")]
        files += sorted(directory.glob("*/*.prediction.json")) + sorted(directory.glob("*/*.report.md"))
        files += sorted(directory.glob("*/*.run.json"))
        for source in files:
            if source.is_file():
                entries.append((f"evaluation/{directory.name}/{source.relative_to(directory).as_posix()}", source.read_bytes()))
    artifacts = ROOT / "artifacts"
    for directory in args.extra:
        directory = directory.resolve()
        if artifacts != directory and artifacts not in directory.parents:
            raise SystemExit(f"extra directory must be inside artifacts/: {directory}")
        for source in sorted(directory.rglob("*")):
            if (source.is_file() and source.suffix.lower() in EXTRA_SUFFIXES and source.stat().st_size <= EXTRA_MAX_BYTES
                    and "runs" not in source.relative_to(artifacts).parts):  # traces never leave the project
                entries.append((f"extras/{source.relative_to(artifacts).as_posix()}", source.read_bytes()))

    for name, data in entries:  # nothing private and nothing credential-shaped may leave the project
        parts = name.split("/")
        if any(part in FORBIDDEN_PARTS for part in parts[1:2]) or parts[-1] == ".env":
            raise SystemExit(f"refusing to bundle a private path: {name}")
        textual = not name.startswith("extras/") or name.lower().endswith(TEXT_SUFFIXES)
        if textual and len(data) < 2_000_000 and guard.find_secret(data.decode("utf-8", "ignore")):
            raise SystemExit(f"refusing to bundle {name}: it contains a credential-shaped string")
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, data in entries:
            bundle.writestr(name, data)
    print(f"bundle: {target}\nfiles: {len(entries)}\nverify exit code: {verify.returncode}")
    return 0 if verify.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
