"""Start Claude Code with a profile dedicated to this repository.

    python .claude/launch.py --check                      # verify everything, print the command, start nothing
    python .claude/launch.py --login                      # sign the project profile in (official flow)
    python .claude/launch.py --model claude-fable-5-2     # start the isolated session

The launcher only reads and writes inside the project: the profile lives in `.claude-profile/` (ignored by
Git), user-level settings, plugins, MCP servers and memory are not loaded, and Claude Code is never updated
from here. It is not an operating-system sandbox: on native Windows shell commands run with the user's rights,
which is why the strict session asks before every shell command. See docs/HARNESS.md.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / ".claude" / "plugins" / "fintech-review"
PROFILE = ROOT / ".claude-profile"
MIN_VERSION = (2, 1, 321)  # first release that can run Claude Fable 5.2; also covers the file-access controls (2.1.314)


def check_project() -> None:
    if not (ROOT / "CLAUDE.md").is_file():
        raise RuntimeError("CLAUDE.md is missing: run the launcher from the complete project.")
    if any(character in str(ROOT) for character in "*?[]{}"):
        raise RuntimeError("Use a project path without glob characters.")
    if PROFILE.is_symlink() or (PROFILE.exists() and PROFILE.resolve() != PROFILE):
        raise RuntimeError("The local Claude profile must be a real directory inside the project.")
    if not (ROOT / ".git").is_dir() or (ROOT / ".git").is_symlink():
        raise RuntimeError("Run `git init` at the root of this standalone project first.")
    for parent in ROOT.parents:
        if (parent / ".git").exists():
            raise RuntimeError(f"The project sits inside another Git repository ({parent}); move it out.")
    ignored = subprocess.run(["git", "-C", str(ROOT), "check-ignore", "-q", ".claude-profile/x"], capture_output=True)
    if ignored.returncode != 0:
        raise RuntimeError(".claude-profile/ is not ignored by Git; restore the project .gitignore before launching.")


def find_executable(explicit: str | None) -> str:
    """Explicit path → CLAUDE_EXE → `claude` on PATH → the binary of the desktop session that runs this script."""
    candidates = [explicit, os.environ.get("CLAUDE_EXE"), shutil.which("claude"), os.environ.get("CLAUDE_CODE_EXECPATH")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            if os.name == "nt" and Path(candidate).suffix.lower() in {".cmd", ".bat"}:
                raise RuntimeError("Use the native claude.exe (or run the launcher inside WSL2), not a .cmd shim.")
            return str(Path(candidate))
    raise RuntimeError("Claude Code executable was not found. Install it officially or pass --claude-path <claude.exe>.")


def read_version(executable: str, env: dict[str, str]) -> tuple[int, int, int]:
    result = subprocess.run([executable, "--version"], cwd=ROOT, env=env, capture_output=True, text=True, check=True, timeout=60)
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", result.stdout)
    if not match:
        raise RuntimeError(f"Cannot read the Claude Code version from: {result.stdout.strip()!r}")
    version = tuple(map(int, match.groups()))
    if version < MIN_VERSION:
        raise RuntimeError(f"Claude Code {'.'.join(map(str, MIN_VERSION))} or newer is required; found {match.group(0)}. "
                           "Update it yourself through the official installer.")
    return version  # type: ignore[return-value]


def launch_settings() -> dict:
    """Strict settings for the isolated session. They are passed with --settings and outrank project settings."""
    excludes = []
    for parent in ROOT.parents:  # ignore instruction files inherited from ancestor directories
        for name in ("CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md", ".claude/rules/**/*.md", "AGENTS.md", ".claude/AGENTS.md"):
            excludes.append((parent / name).as_posix())
    settings: dict = {
        "autoMemoryEnabled": False,
        "disableClaudeAiConnectors": True,
        "plansDirectory": "./.claude-profile/plans",
        "claudeMdExcludes": excludes,
        "syncClaudeAiSkills": False,
        "syncClaudeAiPlugins": False,
        "permissions": {
            "defaultMode": "default",
            "disableBypassPermissionsMode": "disable",
            "disableAutoMode": "disable",
            "blockReadsOutsideWorkingDirectories": True,
            "blockWritesOutsideWorkingDirectories": True,
            "ask": ["Bash", "PowerShell"],
            "deny": ["Monitor", "SearchPlugins", "SuggestPluginInstall"],
        },
    }
    if os.name != "nt":  # the sandbox exists on macOS, Linux and WSL2 only
        settings["sandbox"] = {
            "enabled": True,
            "failIfUnavailable": True,
            "allowUnsandboxedCommands": False,
            "autoAllowBashIfSandboxed": False,
            "network": {"allowedDomains": ["pypi.org", "files.pythonhosted.org", "generativelanguage.googleapis.com"]},
        }
    return settings


def write_inside_profile(name: str, payload: dict) -> Path:
    target = PROFILE / name
    if target.is_symlink() or (target.exists() and target.resolve() != target):
        raise RuntimeError(f"{name} must be a regular file inside the project profile.")
    target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="Start Claude Code with the project-local profile.")
    parser.add_argument("--model", help="model ID available to your Claude account, e.g. claude-fable-5-2")
    parser.add_argument("--login", action="store_true", help="sign the project profile in through the official flow")
    parser.add_argument("--check", action="store_true", help="run all checks and print the launch command without starting")
    parser.add_argument("--claude-path", help="path to the native Claude Code executable if it is not on PATH")
    args = parser.parse_args()

    check_project()
    executable = find_executable(args.claude_path)
    env = dict(os.environ, CLAUDE_CONFIG_DIR=str(PROFILE))
    env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    env["DISABLE_UPDATES"] = "1"
    for name in ("CLAUDE_CODE_PROJECT_DIR_NAME", "CLAUDE_CODE_PLUGIN_DIRS", "ENABLE_CLAUDEAI_MCP_SERVERS"):
        env.pop(name, None)
    for name in [key for key in env if key.startswith("CLAUDE_CODE_") and key not in ("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "CLAUDE_CODE_GIT_BASH_PATH")]:
        env.pop(name)  # do not inherit the state of a desktop session that happens to run this script
    env.pop("CLAUDECODE", None)

    version = read_version(executable, env)
    PROFILE.mkdir(mode=0o700, exist_ok=True)
    if args.login:
        return subprocess.run([executable, "auth", "login"], cwd=ROOT, env=env).returncode
    settings_file = write_inside_profile("launch-settings.json", launch_settings())
    mcp_file = write_inside_profile("empty-mcp.json", {"mcpServers": {}})
    command = [
        executable,
        "--setting-sources", "project",
        "--settings", str(settings_file),
        "--strict-mcp-config", "--mcp-config", str(mcp_file),
        "--no-chrome",
        "--plugin-dir", str(PLUGIN),
        "--permission-mode", "default",
    ]
    if args.model:
        command.extend(["--model", args.model])
    if args.check:
        print(json.dumps({
            "project_root": str(ROOT), "executable": executable, "version": ".".join(map(str, version)),
            "profile": str(PROFILE), "settings": str(settings_file), "plugin": str(PLUGIN),
            "sandbox": "os-level" if os.name != "nt" else "none (native Windows): shell commands are confirmed by the user",
            "command": command,
        }, indent=2, ensure_ascii=False))
        return 0
    return subprocess.run(command, cwd=ROOT, env=env).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"Claude Code launcher: {exc}", file=sys.stderr)
        sys.exit(1)
