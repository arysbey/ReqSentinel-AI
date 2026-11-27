"""Build the sanitized audit archive of a stage (stage 5Ж; required for every later milestone):

    python tools/make_audit_bundle.py --stage 5z --summary AUDIT_SUMMARY.md [--evidence PATH ...] [--organizer]
        [--trace RUN_DIR ...] [--spend]

The archive `review-bundle/reqsentinel-audit-<stage>-<commit>.zip` holds:
- `AUDIT_SUMMARY.md` (written by the lead for this stage) and `SHA256SUMS.txt` over every other entry;
- `repository/` — the tracked files of HEAD (`git archive`), without organizer inputs, the held-out documents and their
  labels; `eval/README.md` with the per-document descriptions of the held-out set replaced by a note;
- `evidence/` — the given files or directories inside the project (never traces, caches or the environment file);
- `organizer/` (`--organizer`, stage 5З) — only the allowlisted organizer files, each checked against its recorded
  SHA-256 (`.claude/hooks/official_hashes.json`) before it is packed; the other inputs are listed in `EXCLUSIONS.md`;
- `traces/` (`--trace`, stage 5З) — the trace folders of named runs under `artifacts/`; a folder of a held-out run, or
  any trace text that carries the heading of a held-out document, stops the build;
- `spend/summary.json` (`--spend`, stage 5З) — totals of the paid ledger per run, model and outcome (no request text);
- `MANIFEST.json` and `EXCLUSIONS.md` — what each entry is and what was left out, and why.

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
ORGANIZER_ALLOWLIST = ("inputs/official/README.md", "inputs/official/docs/requirements.md", "inputs/official/.gitignore")
EXCLUSIONS = {
    "inputs/official/.env.example": "файл окружения организаторов: по правилу имён `.env*` в архив не включается и не "
                                    "открывается; его SHA-256 записан в `.claude/hooks/official_hashes.json`",
    "inputs/kickoff-transcript.txt": "запись выступления на открытии может содержать имена и другие персональные данные; "
                                     "автоматически это не проверить, поэтому файл не включён (SHA-256 — в "
                                     "`.claude/hooks/official_hashes.json`); включается только по решению владельца",
    "inputs/chatgpt-work/**": "ручные гипотезы о дефектах официального документа и чужая переписка: не материалы "
                              "организаторов, в приложении и оценке не используются",
    "eval/heldout/**, eval/labels/heldout/**": "отложенная выборка и её разметка (ожидаемые ответы); выборка "
                                               "потенциально раскрыта (eval/EXPOSURE.md, п. 6), но в архив не кладётся",
    "трассы прогонов отложенной выборки": "содержат тексты отложенных документов",
    ".env, ключи, .venv, node_modules, кэши, .git": "секреты, зависимости и служебные файлы",
    "artifacts/cost/paid-ledger.jsonl": "заменён сводкой `spend/summary.json` (итоги без идентификаторов запросов)",
}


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


def organizer_entries() -> dict[str, bytes]:
    """The allowlisted organizer files, each verified against its recorded SHA-256 (a mismatch stops the build)."""
    import json

    recorded = json.loads((ROOT / ".claude" / "hooks" / "official_hashes.json").read_text(encoding="utf-8"))
    entries = {}
    for name in ORGANIZER_ALLOWLIST:
        data = (ROOT / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != recorded.get(name):
            raise SystemExit(f"organizer file differs from its recorded hash: {name}")
        entries[f"organizer/{name.removeprefix('inputs/')}"] = data
    return entries


def heldout_markers() -> list[str]:
    """The first heading of each held-out document: a trace that contains one belongs to a held-out run."""
    markers = []
    for path in sorted((ROOT / "eval" / "heldout").glob("*.md")):
        heading = next((line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()), "")
        if len(heading) >= 12:
            markers.append(heading)
    return markers


def trace_entries(folder: Path, markers: list[str]) -> dict[str, bytes]:
    folder = folder.resolve()
    artifacts = ROOT / "artifacts"
    if artifacts not in folder.parents or not folder.is_dir():
        raise SystemExit(f"a trace folder must be a directory under artifacts/: {folder.name}")
    relative = folder.relative_to(ROOT).as_posix()
    if "heldout" in relative.lower():
        raise SystemExit(f"refusing to bundle traces of a held-out run: {relative}")
    entries = {}
    for path in sorted(item for item in folder.rglob("*") if item.is_file()):
        name = path.relative_to(ROOT).as_posix()
        if "heldout" in name.lower() or any(part.startswith(".env") for part in name.split("/")):
            raise SystemExit(f"refusing to bundle traces of a held-out run: {name}")
        data = path.read_bytes()
        text = data.decode("utf-8", "replace")
        if any(marker in text for marker in markers):
            raise SystemExit(f"refusing to bundle {name}: it carries the text of a held-out document")
        entries[f"traces/{name.removeprefix('artifacts/')}"] = data
    if not entries:
        raise SystemExit(f"trace folder is empty: {relative}")
    return entries


def spend_summary(ledger: Path) -> bytes:
    """Totals of the paid ledger: per run, model and outcome; no request identifiers and no prompt text."""
    import json

    rows = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()]
    reserved = {row["id"]: row for row in rows if row.get("event") == "reserve"}
    settled = [row for row in rows if row.get("event") != "reserve"]
    summary: dict = {"charged_usd": round(sum(float(row.get("charged_usd") or 0) for row in settled), 6),
                     "requests_settled": len(settled), "requests_reserved": len(reserved),
                     "open_reservations": len(set(reserved) - {row["id"] for row in settled}),
                     "by_run": {}, "by_model": {}, "by_outcome": {}}
    for row in settled:
        origin = reserved.get(row["id"], {})
        charged = float(row.get("charged_usd") or 0)
        usage = row.get("usage") or {}
        for key, value in (("by_run", origin.get("run_id") or "?"), ("by_model", origin.get("model") or "?"),
                           ("by_outcome", (row.get("outcome") or "?").split(":")[0])):
            slot = summary[key].setdefault(value, {"requests": 0, "charged_usd": 0.0, "input_tokens": 0,
                                                   "output_tokens": 0})
            slot["requests"] += 1
            slot["charged_usd"] = round(slot["charged_usd"] + charged, 6)
            slot["input_tokens"] += int(usage.get("input_tokens") or 0)
            slot["output_tokens"] += int(usage.get("output_tokens") or 0)
    return (json.dumps(summary, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def exclusions_text() -> str:
    lines = ["# Что не включено в архив и почему", ""]
    lines += [f"- `{name}` — {why}." for name, why in EXCLUSIONS.items()]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stage", required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, action="append", default=[])
    parser.add_argument("--organizer", action="store_true", help="pack the allowlisted organizer files (hash-checked)")
    parser.add_argument("--trace", type=Path, action="append", default=[], help="a run trace folder under artifacts/")
    parser.add_argument("--spend", action="store_true", help="pack a summary of the paid ledger")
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
    if args.organizer:
        entries.update(organizer_entries())
    markers = heldout_markers() if args.trace else []
    for folder in args.trace:
        entries.update(trace_entries(folder, markers))
    if args.spend:
        entries["spend/summary.json"] = spend_summary(ROOT / "artifacts" / "cost" / "paid-ledger.jsonl")
    entries["EXCLUSIONS.md"] = exclusions_text().encode("utf-8")
    kinds = {"repository": "tracked file of HEAD", "evidence": "stage evidence", "organizer": "organizer file, hash-checked",
             "traces": "run trace, sanitized", "spend": "ledger totals", "EXCLUSIONS.md": "exclusions"}
    import json

    entries["MANIFEST.json"] = (json.dumps({"stage": args.stage, "commit": commit, "entries": {
        name: kinds.get(name.split("/", 1)[0], "other") for name in sorted(entries)}}, ensure_ascii=False, indent=2)
        + "\n").encode("utf-8")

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
