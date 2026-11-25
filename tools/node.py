"""Run the project-local Node.js and npm without any global installation.

Node.js comes from the `nodejs-wheel-binaries` development dependency (pinned in uv.lock) and lives inside .venv.
The npm cache is kept in .cache/npm. Commands run in ui/ (the web interface) unless --cwd is given.

Usage (from the project root):
    .venv/Scripts/python tools/node.py npm ci
    .venv/Scripts/python tools/node.py npm run build
    .venv/Scripts/python tools/node.py npm run typecheck
    .venv/Scripts/python tools/node.py node --version
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def node_home() -> Path:
    try:
        import nodejs_wheel
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise SystemExit("Node.js is not installed in the project environment. Run `uv sync` first.") from exc
    return Path(nodejs_wheel.__file__).resolve().parent


def environment(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = str(home) + os.pathsep + env.get("PATH", "")
    env["npm_config_cache"] = str(ROOT / ".cache" / "npm")
    env["npm_config_update_notifier"] = "false"
    env["npm_config_fund"] = "false"
    env["npm_config_audit"] = "false"
    return env


def main(argv: list[str]) -> int:
    cwd = ROOT / "ui"
    if argv[:1] == ["--cwd"]:
        cwd, argv = (ROOT / argv[1]).resolve(), argv[2:]
        if ROOT not in (cwd, *cwd.parents):
            raise SystemExit("--cwd must stay inside the project")
    if not argv or argv[0] not in ("node", "npm", "npx"):
        print(__doc__)
        return 2
    home = node_home()
    node = home / ("node.exe" if sys.platform == "win32" else "bin/node")
    if not node.exists():
        node = home / "node"
    tool, rest = argv[0], argv[1:]
    if tool == "node":
        command = [str(node), *rest]
    else:
        cli = home / "lib" / "node_modules" / "npm" / "bin" / f"{tool}-cli.js"
        command = [str(node), str(cli), *rest]
    return subprocess.run(command, cwd=cwd, env=environment(home)).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
