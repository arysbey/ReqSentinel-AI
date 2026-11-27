"""Build the sanitized audit archive of a stage (stage 5Ж; required for every later milestone):

    python tools/make_audit_bundle.py --stage 5zh --summary AUDIT_SUMMARY.md [--evidence PATH ...]

The archive `review-bundle/reqsentinel-audit-<stage>-<commit>.zip` holds:
- `AUDIT_SUMMARY.md` (written by the lead for this stage) and `SHA256SUMS.txt` over every other entry;
- `repository/` — the tracked files of HEAD (`git archive`), without organizer inputs, the held-out documents and their
  labels; `eval/README.md` with the per-document descriptions of the held-out set replaced by a note;
- `evidence/` — the given files or directories inside the project (never traces, caches or the environment file).

Every text entry is sanitized (absolute paths of the project and of the user's home folder become `<project>` and
`<home>`) and then scanned: a credential-shaped string or an e-mail address (other than the commit trailer, the local
author and RFC 2606 placeholder domains) stops the build, and only the entry name is printed. Nothing is uploaded; earlier archives are kept.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import io
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "review-bundle"
EXCLUDED_PREFIXES = ("inputs/", "eval/heldout/", "eval/labels/heldout/", ".claude-profile/")
FORBIDDEN_PARTS = {".env", ".venv", "venv", "node_modules", "__pycache__", ".cache", ".git", "runs", "traces",
                   ".claude-profile", "heldout"}
TEXT_SUFFIXES = {".md", ".json", ".jsonl", ".txt", ".py", ".ts", ".tsx", ".css", ".toml", ".lock", ".yml", ".yaml",
                 ".html", ".js", ".cfg", ".ini", ".csv", ".log", ""}
ALLOWED_EMAILS = {"noreply@anthropic.com", "reqsentinel@localhost"}
RESERVED_DOMAIN = re.compile(r"@(?:[\w.-]+\.)?(?:invalid|test|example|localhost)$|@example\.(?:com|org|net)$")  # RFC 2606
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _personal_emails(text: str) -> list[str]:
    return [m for m in EMAIL.findall(text) if m.lower() not in ALLOWED_EMAILS and not RESERVED_DOMAIN.search(m.lower())]
HOME = re.compile(r"[A-Za-z]:(?:\\\\|\\|/)+Users(?:\\\\|\\|/)+[^\\/\s\"'<>]+", re.IGNORECASE)
HELDOUT_LIST = re.compile(r"(?ms)^Heldout:\n(?:- `heldout/[^\n]*\n)+")


def load_guard():
    spec = importlib.util.spec_from_file_location("project_guard", ROOT / ".claude" / "hooks" / "guard.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sanitize(text: str) -> str:
    for root in {str(ROOT), ROOT.as_posix(), str(ROOT).replace("\\", "\\\\")}:
        text = text.replace(root, "<project>")
    return HOME.sub("<home>", text)


def redact_eval_readme(text: str) -> str:
    text, count = HELDOUT_LIST.subn("Heldout: описания документов отложенной выборки в архив не включены "
                                    "(их состав — `eval/labels/heldout.sha256`).\n", text)
    if count != 1:
        raise SystemExit("eval/README.md: the held-out list was not found exactly once; refusing to guess the redaction")
    return text


def _allowed(name: str) -> bool:
    parts = name.split("/")
    return not (set(parts) & FORBIDDEN_PARTS) and not any(part.startswith(".env") for part in parts)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stage", required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, action="append", default=[])
    args = parser.parse_args()

    commit = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True,
                            check=True).stdout.strip()
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", "--format=zip", "HEAD"], capture_output=True,
                             check=True).stdout
    entries: dict[str, bytes] = {}
    with zipfile.ZipFile(io.BytesIO(archive)) as tracked:
        for info in tracked.infolist():
            name = info.filename
            if info.is_dir() or name.startswith(EXCLUDED_PREFIXES) or not _allowed(name):
                continue
            data = tracked.read(info)
            if name == "eval/README.md":
                data = redact_eval_readme(data.decode("utf-8")).encode("utf-8")
            entries[f"repository/{name}"] = data
    for source in args.evidence:
        source = source.resolve()
        if ROOT != source and ROOT not in source.parents:
            raise SystemExit(f"evidence must be inside the project: {source.name}")
        files = [source] if source.is_file() else sorted(path for path in source.rglob("*") if path.is_file())
        for path in files:
            relative = path.relative_to(ROOT).as_posix()
            if not _allowed(relative) or relative.startswith(EXCLUDED_PREFIXES):
                continue
            entries[f"evidence/{relative}"] = path.read_bytes()

    guard = load_guard()
    clean: dict[str, bytes] = {}
    for name, data in sorted(entries.items()):
        if Path(name).suffix.lower() in TEXT_SUFFIXES:
            text = sanitize(data.decode("utf-8", "replace"))
            if guard.find_secret(text):
                raise SystemExit(f"refusing to bundle {name}: it contains a credential-shaped string")
            if _personal_emails(text):
                raise SystemExit(f"refusing to bundle {name}: it contains an e-mail address")
            if HOME.search(text):
                raise SystemExit(f"refusing to bundle {name}: a home-folder path survived sanitizing")
            data = text.encode("utf-8")
        clean[name] = data
    summary = sanitize(args.summary.read_text(encoding="utf-8"))
    if guard.find_secret(summary) or _personal_emails(summary):
        raise SystemExit("refusing to bundle AUDIT_SUMMARY.md: it contains a credential-shaped string or an e-mail")
    sums = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in sorted(clean.items()))
    sums += f"{hashlib.sha256(summary.encode('utf-8')).hexdigest()}  AUDIT_SUMMARY.md\n"

    OUT_DIR.mkdir(exist_ok=True)
    target = OUT_DIR / f"reqsentinel-audit-{args.stage}-{commit}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("AUDIT_SUMMARY.md", summary)
        bundle.writestr("SHA256SUMS.txt", sums)
        for name, data in sorted(clean.items()):
            bundle.writestr(name, data)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    print(f"archive: {target.relative_to(ROOT).as_posix()}\nentries: {len(clean) + 2}\nbytes: {target.stat().st_size}\n"
          f"sha256: {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
