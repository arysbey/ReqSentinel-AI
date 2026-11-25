#!/usr/bin/env python3
"""Project guard hook for Claude Code (PreToolUse and PostToolUse). Standard library only.

What it enforces
  * Write/Edit stay inside the project (plus the session scratchpad and this project's memory folder).
  * Organizer originals under inputs/ are read-only; `.env`, the local Claude profile and `.git` internals
    are never written by tools; `.env` and the profile are never read.
  * Changing the harness itself (.claude/settings*.json, .claude/hooks/, .claude/launch.py) needs the user's consent.
  * Tool input must not contain credentials (API keys, tokens, private keys).
  * Shell commands that publish, touch global configuration, install globally, reach sibling projects or
    credential folders, mention `.env`, print secrets or overwrite protected files are denied;
    destructive-but-local commands ask the user.
  * `git commit` is refused when the staged changes contain secrets or protected paths.
  * After every shell command the organizer files are re-hashed; a mismatch stops the session loudly.
  * If the guard itself fails, the user is asked instead of the action passing silently.

What it is NOT: an operating-system sandbox. Shell text is matched heuristically; a script started by an
allowed command (python, uv, pytest) runs with the user's full rights and is not inspected. See docs/HARNESS.md.

Protocol: JSON on stdin; a decision is printed as JSON on stdout (exit 0) or, for a hard stop after the
fact, a message on stderr with exit code 2.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path, PureWindowsPath

HOOK_DIR = Path(__file__).resolve().parent
HASH_FILE = HOOK_DIR / "official_hashes.json"

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ключ Google API", re.compile(r"AIza[0-9A-Za-z_\-]{35}")),
    ("ключ Anthropic", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("ключ OpenAI", re.compile(r"sk-(?:proj-)?[A-Za-z0-9_\-]{32,}")),
    ("токен GitHub", re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,}")),
    ("ключ AWS", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("токен Slack", re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}")),
    ("закрытый ключ", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY")),
]
SECRET_NAME = r"[A-Za-z_]*(?:API_?KEY|TOKEN|SECRET|PASSWORD)[A-Za-z_]*"
ENV_FILE = re.compile(r"(?:^|[\s/\\\"'=@<>(])\.env(?!\.example)(?![\w-])", re.IGNORECASE)
ENV_SAFE_HEADS = {"ls", "dir", "test", "[", "[[", "stat", "git"}  # may name .env without revealing or changing it
ENV_SAFE_GIT = {"check-ignore", "status", "ls-files", "log"}

# Paths relative to the project root (POSIX form, lower case).
WRITE_PROTECTED = ("inputs/official/", "inputs/kickoff-transcript.txt", "inputs/sha256sums", ".claude-profile/", ".git/")
READ_PROTECTED = (".claude-profile/",)
HARNESS_FILES = (".claude/settings.json", ".claude/settings.local.json", ".claude/hooks/", ".claude/launch.py")
PROTECTED_MARKERS = ("inputs/official", "kickoff-transcript", "inputs/sha256sums", ".claude-profile")
# Folders in the user's home that hold credentials or global tool configuration.
SENSITIVE_HOME = (".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker", ".claude", ".config/gh", ".config/gcloud",
                  ".git-credentials", ".netrc", ".npmrc", ".pypirc")

DESTRUCTIVE_HEADS = {
    "rm", "rmdir", "rd", "del", "erase", "mv", "move", "tee", "truncate", "shred", "chmod", "chown", "touch", "ln", "mklink",
    "ren", "rename", "remove-item", "ri", "move-item", "mi", "set-content", "add-content", "ac", "out-file", "clear-content",
    "new-item", "ni", "rename-item", "rni",
}
COPY_HEADS = {"cp", "copy", "copy-item", "cpi", "xcopy", "robocopy"}
GIT_REWRITERS = {"checkout", "restore", "rm", "mv", "clean", "apply", "stash"}
SEGMENT_SPLIT = re.compile(r"\|\||&&|[;\n|&]")
REDIRECT = re.compile(r"(?:^|[^>&\-=])[0-9]?>{1,2}\s*(?!&)[\"']?([^\s\"'|;&<>()]+)")

DENY_COMMANDS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bgit\s+(?:[-\w=.\"' ]+\s+)?push\b", re.I), "публикация в удалённый репозиторий (git push) остаётся за пользователем"),
    (re.compile(r"\bgit\s+remote\s+(?:add|set-url)\b", re.I), "удалённые репозитории не изменяются"),
    (re.compile(r"\bgh\s+(?:repo\s+(?:create|edit|delete)|pr\s+create|release\s+create|gist\s+create|secret\s+set)\b", re.I), "публикация через GitHub CLI запрещена"),
    (re.compile(r"\bgit\s+config\b(?![^|;&\n]*--(?:get|list)\b)[^|;&\n]*--(?:global|system)\b", re.I), "глобальные настройки Git не изменяются"),
    (re.compile(r"\bsetx\b|\[(?:System\.)?Environment\]::SetEnvironmentVariable", re.I), "системные переменные окружения не изменяются"),
    (re.compile(r"\b(?:npm|pnpm|yarn)\s+(?:install|i|add)\b[^|;&\n]*\s(?:-g|--global)\b", re.I), "глобальная установка пакетов запрещена"),
    (re.compile(r"\bpip3?\s+install\b[^|;&\n]*--user\b|\buv\s+tool\s+install\b|\bpipx\s+install\b", re.I), "установка пакетов вне окружения проекта запрещена"),
    (re.compile(r"\b(?:winget|choco|scoop)\s+(?:install|upgrade|uninstall)\b", re.I), "системная установка программ запрещена"),
    (re.compile(r"\bclaude(?:\.exe)?[\"']?\s+(?:update|install|mcp\s+add|plugin\s+(?:install|marketplace)|config\s+set)\b", re.I), "глобальная конфигурация Claude Code не изменяется"),
    (re.compile(r"(?:^|[;&|\n]\s*)(?:format|diskpart|bcdedit|shutdown)\s|\breg\s+(?:add|delete)\b", re.I), "системная команда запрещена"),
    (re.compile(r"\b(?:echo|printf|printenv|Write-Output|Write-Host)\b[^|;&\n]*(?:\$\{?|\$env:|%)" + SECRET_NAME, re.I), "значения секретов из окружения не выводятся"),
    (re.compile(r"(?:^|[;&|\n]\s*)(?:env|printenv|set|export\s+-p)\s*(?:$|[;&|\n])|\b(?:Get-ChildItem|gci|dir|ls)\s+env:\s*(?:$|[;&|\n])", re.I), "полный вывод переменных окружения раскрывает ключи"),
]
ASK_COMMANDS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bgit\s+reset\s+--hard\b|\bgit\s+clean\s+-[a-z]*f|\bgit\s+checkout\s+(?:--\s+)?\.(?:\s|$)|\bgit\s+restore\s+(?:--\S+\s+)*\.(?:\s|$)", re.I), "команда безвозвратно отбрасывает локальные изменения"),
    (re.compile(r"\brm\s+(?:-[a-z]*r[a-z]*|--recursive)\b|\bRemove-Item\b[^|;&\n]*-Recurse|\b(?:rd|rmdir)\s+/s\b", re.I), "рекурсивное удаление"),
    (re.compile(r"\bgit\s+(?:branch\s+-D|rebase|filter-branch|commit\s+[^|;&\n]*--amend|tag\s+-d)\b", re.I), "переписывание истории Git"),
]

ABSOLUTE_PATH = re.compile(
    r"""(?<![\w/\\])[A-Za-z]:[\\/][^\s"'<>|;&()]*"""          # C:\... or C:/...
    r"""|(?<![\w.$}/:\\])/[\w.][^\s"'<>|;&()]*"""              # /c/Users/..., /home/...
    r"""|(?<![\w/\\])~[\\/][^\s"'<>|;&()]*"""                  # ~/...
    r"""|(?:\$HOME|\$\{HOME\}|\$env:USERPROFILE|%USERPROFILE%)[^\s"'<>|;&()]*"""
)
QUOTED = re.compile(r'"([^"\n]*)"|\'([^\'\n]*)\'')
PATH_START = re.compile(r"(?:[A-Za-z]:[\\/]|/[\w.]|~[\\/]|\$HOME|\$\{HOME\}|\$env:USERPROFILE|%USERPROFILE%)")
VIRTUAL_ROOTS = ("/dev/", "/proc/", "/usr/", "/bin/", "/etc/", "/tmp/", "/mingw64/", "/var/")


# ----------------------------------------------------------------------------- paths


def project_root() -> Path:
    override = os.environ.get("CLAUDE_PROJECT_DIR")
    return Path(override).resolve() if override else HOOK_DIR.parents[1]


def to_native(raw: str) -> str:
    """Accept Git Bash (/c/Users/..), WSL (/mnt/c/..) and Windows spellings."""
    raw = raw.strip().strip("\"'").replace("\x00", "")
    for variable in ("$HOME", "${HOME}", "$env:USERPROFILE", "%USERPROFILE%"):
        raw = raw.replace(variable, "~")
    raw = os.path.expanduser(raw)
    match = re.match(r"^/(?:mnt/)?([a-zA-Z])(?:/(.*))?$", raw)
    if os.name == "nt" and match:
        raw = f"{match.group(1).upper()}:\\{(match.group(2) or '').replace('/', os.sep)}"
    return raw


def resolve(raw: str, cwd: Path) -> Path:
    """Absolute path with `..`, symlinks and junctions resolved."""
    path = Path(to_native(raw))
    if not path.is_absolute():
        path = cwd / path
    try:
        return path.resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        return Path(os.path.abspath(path))


def inside(path: Path, root: Path) -> bool:
    """Component-wise containment, case-insensitive on Windows: `C:\\x\\BCC Hack 2` is NOT inside `C:\\x\\BCC Hack`."""
    fold = (lambda value: value.casefold()) if os.name == "nt" else (lambda value: value)
    a = [fold(part) for part in path.parts]
    b = [fold(part) for part in root.parts]
    return len(a) >= len(b) and a[: len(b)] == b


def relative_key(path: Path, root: Path) -> str:
    return "/".join(path.parts[len(root.parts):]).casefold()


def session_roots(payload: dict, root: Path, write: bool) -> list[Path]:
    """Places outside the project that belong to the session: scratchpad, and this project's Claude state."""
    roots = [resolve(str(Path(tempfile.gettempdir()) / "claude"), root)]
    if payload.get("scratchpad_dir"):
        roots.append(resolve(str(payload["scratchpad_dir"]), root))
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(PureWindowsPath(root)) if os.name == "nt" else str(root))
    state = config / "projects" / slug
    roots.append(resolve(str(state / "memory" if write else state), root))
    return roots


def is_env_file(path: Path) -> bool:
    name = path.name.casefold()
    return name == ".env" or (name.startswith(".env.") and name != ".env.example")


def protected_for_write(target: Path, root: Path) -> bool:
    if not inside(target, root):
        return False
    key = relative_key(target, root)
    return is_env_file(target) or key == "inputs" or any(key == item.rstrip("/") or key.startswith(item) for item in WRITE_PROTECTED)


def is_harness_file(target: Path, root: Path) -> bool:
    if not inside(target, root):
        return False
    key = relative_key(target, root)
    return any(key == item or (item.endswith("/") and key.startswith(item)) for item in HARNESS_FILES)


def in_sensitive_home(target: Path) -> bool:
    home = Path.home()
    return any(inside(target, home / Path(item)) for item in SENSITIVE_HOME)


# ----------------------------------------------------------------------------- decisions


def decide(event: str, decision: str, reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "permissionDecision": decision,
                                             "permissionDecisionReason": f"[project guard] {reason}"}}, ensure_ascii=True))
    sys.exit(0)


def find_secret(text: str) -> str | None:
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return label
    return None


def written_text(tool_input: dict) -> str:
    parts = [str(tool_input.get(field, "")) for field in ("content", "new_string", "new_source")]
    for edit in tool_input.get("edits") or []:  # MultiEdit
        if isinstance(edit, dict):
            parts.append(str(edit.get("new_string", "")))
    return "\n".join(parts)


def check_file_tool(payload: dict, root: Path, cwd: Path, write: bool) -> None:
    tool_input = payload.get("tool_input") or {}
    raw = tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path")
    if write:
        label = find_secret(written_text(tool_input))
        if label:
            decide("PreToolUse", "deny", f"в записываемом тексте обнаружен секрет ({label}). Секреты хранятся только в .env.")
    if not raw:
        return
    target = resolve(str(raw), cwd)
    if inside(target, root):
        key = relative_key(target, root)
        if is_env_file(target):
            decide("PreToolUse", "deny", "файл .env содержит секреты: инструменты его не читают и не изменяют. Ключ вписывает пользователь.")
        if write and protected_for_write(target, root):
            decide("PreToolUse", "deny", f"исходные материалы организаторов и служебные каталоги неизменяемы: {key}")
        if not write and any(key.startswith(item) for item in READ_PROTECTED):
            decide("PreToolUse", "deny", f"каталог локального профиля Claude не читается: {key}")
        if write and is_harness_file(target, root):
            decide("PreToolUse", "ask", f"изменяется защитный харнесс проекта ({key}): нужно согласие пользователя")
    elif any(inside(target, extra) for extra in session_roots(payload, root, write)):
        pass
    elif write:
        decide("PreToolUse", "deny", f"запись за пределами проекта запрещена: {target}")
    elif in_sensitive_home(target):
        decide("PreToolUse", "deny", f"каталоги с учётными данными и глобальной конфигурацией не читаются: {target}")
    else:
        decide("PreToolUse", "ask", f"чтение файла за пределами проекта: {target}")


def staged_problem(root: Path) -> str | None:
    try:
        names = subprocess.run(["git", "-C", str(root), "diff", "--cached", "--name-only", "-z"], capture_output=True,
                               timeout=15).stdout.decode("utf-8", "replace").split("\0")
        diff = subprocess.run(["git", "-C", str(root), "diff", "--cached", "-U0", "--no-color"], capture_output=True,
                              timeout=15).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return None
    for name in filter(None, names):
        key = name.casefold()
        base = key.rsplit("/", 1)[-1]
        if key.startswith(("inputs/", ".claude-profile/", "submission/", "artifacts/")) or base == ".env" or (
                base.startswith(".env.") and base != ".env.example"):
            return f"в индексе Git файл, который не должен попадать в репозиторий: {name}"
    added = "\n".join(line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++"))
    label = find_secret(added)
    return f"в подготовленных к коммиту изменениях обнаружен секрет ({label})" if label else None


def tokens_of(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def head_of(tokens: list[str]) -> tuple[str, list[str]]:
    while tokens and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", tokens[0]):
        tokens = tokens[1:]  # VAR=value prefixes
    if not tokens:
        return "", []
    return re.split(r"[\\/]", tokens[0])[-1].casefold().removesuffix(".exe"), tokens


def write_targets(command: str) -> list[str]:
    """Arguments that a command would create, change or delete (best effort, per simple command)."""
    targets: list[str] = [match.group(1) for match in REDIRECT.finditer(command)]
    for segment in SEGMENT_SPLIT.split(command):
        head, tokens = head_of(tokens_of(segment.strip()))
        if not head:
            continue
        arguments = [token for token in tokens[1:] if not re.fullmatch(r"-{1,2}[\w-]+|/[A-Za-z?]", token)]
        if head in DESTRUCTIVE_HEADS:
            targets += arguments
        elif head in COPY_HEADS and arguments:
            targets.append(arguments[-1])
        elif head in ("sed", "perl") and any(re.match(r"-[a-hj-z]*i", token) for token in tokens[1:]):
            targets += arguments[-1:]
        elif head == "git" and len(tokens) > 1 and tokens[1].casefold() in GIT_REWRITERS:
            targets += [token for token in arguments[1:] if token != "--"]
    return targets


def mentions_env_file(command: str) -> bool:
    """True when a simple command names a `.env` file and is not one of the few commands that only test for it."""
    for segment in SEGMENT_SPLIT.split(command):
        if not ENV_FILE.search(segment):
            continue
        head, tokens = head_of(tokens_of(segment.strip()))
        if head in ENV_SAFE_HEADS and (head != "git" or (len(tokens) > 1 and tokens[1].casefold() in ENV_SAFE_GIT)):
            continue
        return True
    return False


def absolute_paths(command: str) -> list[str]:
    """Absolute paths mentioned in a command; a quoted string that starts like a path is taken whole (spaces included)."""
    found: list[str] = []
    for match in QUOTED.finditer(command):
        content = (match.group(1) if match.group(1) is not None else match.group(2)).strip()
        if PATH_START.match(content):
            found.append(content)
        else:
            found += [inner.group(0) for inner in ABSOLUTE_PATH.finditer(content)]
    found += [match.group(0) for match in ABSOLUTE_PATH.finditer(QUOTED.sub(" ", command))]
    return found


def check_command(payload: dict, root: Path, cwd: Path) -> None:
    command = str((payload.get("tool_input") or {}).get("command") or "")
    if not command.strip():
        return
    label = find_secret(command)
    if label:
        decide("PreToolUse", "deny", f"в команде обнаружен секрет ({label}). Секреты не передаются в командной строке.")
    for pattern, reason in DENY_COMMANDS:
        if pattern.search(command):
            decide("PreToolUse", "deny", reason)
    if mentions_env_file(command):
        decide("PreToolUse", "deny", "команда обращается к файлу .env: его содержимое не читается, не выводится, не копируется "
                                     "и не изменяется инструментами")

    allowed = session_roots(payload, root, write=True)
    ask_reason: str | None = None
    for raw in write_targets(command):
        flat = raw.replace("\\", "/").casefold().strip("\"'")
        if flat.startswith("/dev/") or (os.name == "nt" and flat.startswith(VIRTUAL_ROOTS)):
            continue
        target = resolve(raw, cwd)
        if any(marker in flat for marker in PROTECTED_MARKERS) or protected_for_write(target, root):
            decide("PreToolUse", "deny", f"команда изменяет защищённый путь ({raw}): исходные материалы организаторов, "
                                         ".env и локальный профиль Claude неизменяемы")
        if is_harness_file(target, root):
            ask_reason = ask_reason or f"команда изменяет защитный харнесс проекта: {raw}"
        elif not inside(target, root) and not any(inside(target, item) for item in allowed):
            ask_reason = ask_reason or f"команда изменяет файл вне проекта: {target}"

    readable = session_roots(payload, root, write=False)
    for raw in absolute_paths(command):
        flat = raw.replace("\\", "/").casefold()
        if re.fullmatch(r"/[a-z?]", flat) or flat.startswith("/dev/") or (os.name == "nt" and flat.startswith(VIRTUAL_ROOTS)):
            continue  # a switch such as /s, or a virtual POSIX path
        target = resolve(raw, cwd)
        if inside(target, root) or any(inside(target, item) for item in readable):
            continue
        if in_sensitive_home(target):
            decide("PreToolUse", "deny", f"каталоги с учётными данными и глобальной конфигурацией недоступны: {target}")
        if target != root.parent and inside(target, root.parent):
            decide("PreToolUse", "deny", f"обращение к соседнему проекту или файлу рядом с проектом запрещено: {target}")

    if re.search(r"\bgit\s+(?:[-\w=.\"' ]+\s+)?commit\b", command, re.I):
        problem = staged_problem(root)
        if problem:
            decide("PreToolUse", "deny", problem)
    if ask_reason:
        decide("PreToolUse", "ask", ask_reason)
    for pattern, reason in ASK_COMMANDS:
        if pattern.search(command):
            decide("PreToolUse", "ask", reason)


def check_originals(root: Path) -> None:
    """PostToolUse: organizer files must still match their recorded SHA-256."""
    try:
        expected = json.loads(HASH_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    broken = []
    for relative, digest in expected.items():
        target = root / relative
        if not target.exists():
            continue  # inputs/ is not part of the repository: a clean clone has no originals to protect
        if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
            broken.append(relative)
    if broken:
        print("[project guard] ИСХОДНЫЕ ФАЙЛЫ ОРГАНИЗАТОРОВ ИЗМЕНЕНЫ: " + ", ".join(broken) +
              ". Остановитесь, сообщите пользователю и восстановите файлы из исходного архива.", file=sys.stderr)
        sys.exit(2)


def main() -> None:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8", "replace") or "{}")
    except ValueError:
        sys.exit(0)  # no tool call can be identified in the input: there is nothing to judge
    if not isinstance(payload, dict):
        sys.exit(0)
    event = payload.get("hook_event_name") or "PreToolUse"
    tool = payload.get("tool_name") or ""
    try:
        root = project_root()
        cwd = resolve(str(payload.get("cwd") or root), root)
        if event == "PostToolUse":
            check_originals(root)
        elif tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            check_file_tool(payload, root, cwd, write=True)
        elif tool in ("Read", "Grep", "Glob"):
            check_file_tool(payload, root, cwd, write=False)
        elif tool in ("Bash", "PowerShell"):
            check_command(payload, root, cwd)
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - the guard must fail safe: ask the user instead of letting the call pass
        if event == "PreToolUse":
            decide("PreToolUse", "ask", f"защитный хук не смог проверить вызов ({type(exc).__name__}); подтвердите действие вручную")
        sys.exit(0)


if __name__ == "__main__":
    main()
