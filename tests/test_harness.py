"""The project guard hook is exercised as Claude Code runs it: a subprocess fed JSON on stdin.

All secrets below are dummies assembled at run time so that no credential-shaped literal sits in the repository.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
GUARD = REPO / ".claude" / "hooks" / "guard.py"
DUMMY_GOOGLE_KEY = "AIza" + "Sy" + "D" * 33
DUMMY_GITHUB_TOKEN = "ghp_" + "a1B2" * 9
DUMMY_PRIVATE_KEY = "-----BEGIN " + "PRIVATE KEY-----"


@pytest.fixture
def project(tmp_path):
    """A throw-away project root with the protected layout, next to a sibling that shares its name prefix."""
    root = tmp_path / "BCC Hack"
    (root / "inputs" / "official" / "docs").mkdir(parents=True)
    (root / "inputs" / "official" / "docs" / "requirements.md").write_text("original", encoding="utf-8")
    (root / "src").mkdir()
    (root / ".env").write_text("GEMINI_API_KEY=dummy", encoding="utf-8")
    (tmp_path / "BCC Hack 2").mkdir()
    (tmp_path / "Genesis Hack").mkdir()
    return root


def run(project: Path, tool: str, tool_input: dict, event: str = "PreToolUse", **extra) -> tuple[str, str]:
    payload = {"hook_event_name": event, "tool_name": tool, "tool_input": tool_input, "cwd": str(project), **extra}
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project), "CLAUDE_CONFIG_DIR": str(project.parent / "claude-config")}
    result = subprocess.run([sys.executable, "-I", str(GUARD)], input=json.dumps(payload).encode("utf-8"), capture_output=True,
                            env=env, timeout=30)
    if event == "PostToolUse":
        return ("block" if result.returncode == 2 else "allow"), result.stderr.decode("utf-8", "replace")
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    if not result.stdout.strip():
        return "allow", ""
    output = json.loads(result.stdout)["hookSpecificOutput"]
    return output["permissionDecision"], output["permissionDecisionReason"]


def decision(project: Path, tool: str, **tool_input) -> str:
    return run(project, tool, tool_input)[0]


# ----------------------------------------------------------------------------- file tools


def test_writes_inside_the_project_are_allowed(project):
    assert decision(project, "Write", file_path=str(project / "src" / "module.py"), content="x = 1") == "allow"
    assert decision(project, "Edit", file_path="src/module.py", old_string="a", new_string="b") == "allow"
    assert decision(project, "Write", file_path=str(project / ".env.example"), content="GEMINI_API_KEY=") == "allow"


@pytest.mark.parametrize("target", [
    "{parent}/BCC Hack 2/file.txt",          # sibling sharing the name prefix
    "{parent}/Genesis Hack/src/app.py",      # unrelated sibling project
    "{root}/../BCC Hack 2/file.txt",         # traversal out of the project
    "{root}/src/../../outside.txt",
    "../outside.txt",                        # relative traversal
])
def test_writes_outside_the_project_are_denied(project, target):
    path = target.format(parent=project.parent, root=project)
    verdict, reason = run(project, "Write", {"file_path": path, "content": "x"})
    assert verdict == "deny" and "за пределами проекта" in reason


def test_windows_and_gitbash_spellings_resolve_to_the_same_place(project):
    if os.name != "nt":
        pytest.skip("Windows path spellings")
    drive, rest = str(project)[0], str(project)[2:].replace("\\", "/")
    assert decision(project, "Write", file_path=f"/{drive.lower()}{rest}/src/a.py", content="x") == "allow"
    assert decision(project, "Write", file_path=str(project).upper() + "\\src\\a.py", content="x") == "allow"  # case-insensitive
    assert decision(project, "Write", file_path=f"/{drive.lower()}{rest} 2/a.py", content="x") == "deny"
    assert decision(project, "Write", file_path=str(project).replace("\\", "/") + "/inputs/official/README.md", content="x") == "deny"


def test_scratchpad_and_project_memory_are_the_only_outside_write_locations(project):
    scratch = project.parent / "scratch"
    assert run(project, "Write", {"file_path": str(scratch / "note.txt"), "content": "x"}, scratchpad_dir=str(scratch))[0] == "allow"
    assert run(project, "Write", {"file_path": str(scratch / "note.txt"), "content": "x"})[0] == "deny"
    slug = "".join(char if char.isalnum() else "-" for char in str(project))
    state = project.parent / "claude-config" / "projects" / slug
    assert decision(project, "Write", file_path=str(state / "memory" / "fact.md"), content="x") == "allow"
    assert decision(project, "Write", file_path=str(state / "settings.json"), content="x") == "deny"
    assert decision(project, "Read", file_path=str(state / "tool-results" / "a.txt")) == "allow"


@pytest.mark.parametrize("relative", ["inputs/official/docs/requirements.md", "inputs/official/new-file.md",
                                      "inputs/kickoff-transcript.txt", ".claude-profile/settings.json", ".git/config", ".env", ".env.local"])
def test_protected_paths_cannot_be_written(project, relative):
    assert decision(project, "Write", file_path=str(project / relative), content="x") == "deny"
    assert decision(project, "Edit", file_path=relative, old_string="a", new_string="b") == "deny"


def test_reads(project):
    assert decision(project, "Read", file_path=str(project / "inputs" / "official" / "docs" / "requirements.md")) == "allow"
    assert decision(project, "Read", file_path=str(project / ".env")) == "deny"
    assert decision(project, "Read", file_path=str(project / ".env.example")) == "allow"
    assert decision(project, "Read", file_path=str(project / ".claude-profile" / "x.json")) == "deny"
    assert decision(project, "Read", file_path=str(project.parent / "Genesis Hack" / "notes.md")) == "ask"


def test_link_into_a_sibling_is_resolved_before_the_check(project):
    link = project / "src" / "link"
    try:
        os.symlink(project.parent / "Genesis Hack", link, target_is_directory=True)
    except (OSError, NotImplementedError):
        if os.name != "nt":
            pytest.skip("symlinks unavailable")
        created = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(project.parent / "Genesis Hack")], capture_output=True)
        if created.returncode != 0:
            pytest.skip("neither symlinks nor junctions can be created here")
    assert decision(project, "Write", file_path=str(link / "stolen.py"), content="x") == "deny"


@pytest.mark.parametrize("secret", [DUMMY_GOOGLE_KEY, DUMMY_GITHUB_TOKEN, DUMMY_PRIVATE_KEY])
def test_secrets_in_written_content_are_refused_without_echoing_them(project, secret):
    verdict, reason = run(project, "Write", {"file_path": str(project / "src" / "config.py"), "content": f"KEY = '{secret}'"})
    assert verdict == "deny" and "секрет" in reason and secret not in reason
    verdict, reason = run(project, "Edit", {"file_path": "src/config.py", "old_string": "x", "new_string": secret})
    assert verdict == "deny" and secret not in reason


# ----------------------------------------------------------------------------- shell commands


@pytest.mark.parametrize("command", [
    "git status && git diff --stat",
    "python -m reqsentinel review --input inputs/official/docs/requirements.md --output artifacts/report.md 2>&1 | tail -5",
    "sha256sum inputs/official/docs/requirements.md > artifacts/hash.txt",
    "cp inputs/official/docs/requirements.md artifacts/copy.md",
    "uv sync && .venv/Scripts/python -m pytest -q 2>/dev/null",
    'git -c user.name="Team" commit -m "message"',
    "git config --get user.name",
    "grep -n GEMINI .env.example",
    '[ -n "$GEMINI_API_KEY" ] && echo "key is set"',
    "rm artifacts/old-report.md",
    "python -c \"print(1 > 0)\"",
])
def test_ordinary_project_commands_pass(project, command):
    assert decision(project, "Bash", command=command) == "allow"


@pytest.mark.parametrize(("command", "fragment"), [
    ("git push origin main", "git push"),
    ("git -C . push", "git push"),
    ("gh repo create team/reqsentinel --public", "GitHub CLI"),
    ("git remote add origin https://example.com/x.git", "удалённые репозитории"),
    ("git config --global user.email a@b.c", "глобальные настройки Git"),
    ("setx GEMINI_API_KEY value", "переменные окружения"),
    ("npm install -g some-tool", "глобальная установка"),
    ("pip install --user requests", "вне окружения проекта"),
    ("claude mcp add server", "конфигурация Claude"),
    ("git add .env", ".env"),
    ("git add -f ./.env", ".env"),
    ("cat .env", ".env"),
    ("Get-Content .env", ".env"),
    ("echo $GEMINI_API_KEY", "секретов"),
    ("Write-Output $env:GEMINI_API_KEY", "секретов"),
    ("env", "переменных окружения"),
    ("rm inputs/official/docs/requirements.md", "защищённый путь"),
    ("echo fixed > inputs/official/docs/requirements.md", "защищённый путь"),
    ("sed -i 's/a/b/' inputs/official/README.md", "защищённый путь"),
    ("mv inputs/official/docs/requirements.md artifacts/", "защищённый путь"),
    ("cp artifacts/new.md inputs/official/docs/requirements.md", "защищённый путь"),
    ("Remove-Item -Recurse inputs", "защищённый путь"),
    ("Set-Content -Path inputs/kickoff-transcript.txt -Value x", "защищённый путь"),
    ("echo KEY=1 >> .env", "защищённый путь"),
    ("git checkout -- inputs/official/README.md", "защищённый путь"),
])
def test_dangerous_commands_are_denied(project, command, fragment):
    verdict, reason = run(project, "Bash", {"command": command})
    assert verdict == "deny" and fragment in reason


def test_sibling_projects_are_out_of_reach_from_the_shell(project):
    sibling = project.parent / "Genesis Hack"
    for command in (f'ls "{sibling}"', f"cat '{sibling}/README.md'", f'Get-ChildItem "{sibling}"', f'cp -r "{project.parent / "BCC Hack 2"}" artifacts/'):
        tool = "PowerShell" if command.startswith("Get-") else "Bash"
        verdict, reason = run(project, tool, {"command": command})
        assert verdict == "deny" and "соседнему проекту" in reason, command
    assert decision(project, "Bash", command=f'ls "{project}/src"') == "allow"


@pytest.mark.parametrize("command", ["git reset --hard HEAD~1", "git clean -fd", "rm -rf artifacts", "Remove-Item -Recurse -Force build",
                                     "git commit --amend -m x", "echo data > ~/elsewhere.txt"])
def test_destructive_local_commands_ask_the_user(project, command):
    assert decision(project, "Bash", command=command) == "ask"


def test_secret_in_a_command_is_denied(project):
    verdict, reason = run(project, "Bash", {"command": f"curl -H 'x-goog-api-key: {DUMMY_GOOGLE_KEY}' https://example.com"})
    assert verdict == "deny" and DUMMY_GOOGLE_KEY not in reason


def test_commit_gate_blocks_staged_secrets_and_protected_files(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "ok.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run([*git, "add", "ok.py"], check=True)
    assert decision(root, "Bash", command='git commit -m "ok"') == "allow"

    (root / "leak.py").write_text(f"KEY = '{DUMMY_GOOGLE_KEY}'\n", encoding="utf-8")
    subprocess.run([*git, "add", "leak.py"], check=True)
    verdict, reason = run(root, "Bash", {"command": 'git commit -m "leak"'})
    assert verdict == "deny" and "секрет" in reason and DUMMY_GOOGLE_KEY not in reason
    subprocess.run([*git, "rm", "-q", "--cached", "leak.py"], check=True)

    (root / "inputs").mkdir()
    (root / "inputs" / "requirements.md").write_text("organizer text\n", encoding="utf-8")
    subprocess.run([*git, "add", "-f", "inputs/requirements.md"], check=True)
    verdict, reason = run(root, "Bash", {"command": "git commit -m inputs"})
    assert verdict == "deny" and "inputs/requirements.md" in reason


# ----------------------------------------------------------------------------- originals and repository state


def test_post_tool_check_detects_a_modified_original(project, monkeypatch):
    """Uses the real hash list: a file with different content at a protected path must stop the session."""
    assert run(project, "Bash", {"command": "true"}, event="PostToolUse")[0] == "block"  # fixture content != organizer hash
    (project / "inputs" / "official" / "docs" / "requirements.md").unlink()
    assert run(project, "Bash", {"command": "true"}, event="PostToolUse")[0] == "allow"  # clean clone: nothing to protect


def test_recorded_hashes_match_local_originals_when_present():
    expected = json.loads((GUARD.parent / "official_hashes.json").read_text(encoding="utf-8"))
    present = {name: digest for name, digest in expected.items() if (REPO / name).exists()}
    if not present:
        pytest.skip("организаторские файлы не входят в репозиторий; локально отсутствуют")
    for name, digest in present.items():
        assert hashlib.sha256((REPO / name).read_bytes()).hexdigest() == digest, f"{name} изменён"


def test_malformed_hook_input_never_blocks(project):
    result = subprocess.run([sys.executable, "-I", str(GUARD)], input=b"not json", capture_output=True, timeout=30)
    assert result.returncode == 0 and not result.stdout.strip()


def test_harness_configuration_is_valid_json_and_well_formed():
    settings = json.loads((REPO / ".claude" / "settings.json").read_text(encoding="utf-8"))
    events = settings["hooks"]
    assert set(events) >= {"PreToolUse", "PostToolUse"}
    for groups in events.values():
        for group in groups:
            assert group["hooks"] and all(hook["type"] == "command" and "guard.py" in hook["command"] for hook in group["hooks"])
    plugin = json.loads((REPO / ".claude" / "plugins" / "fintech-review" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["name"] == "fintech-review"
    for definition in [*(REPO / ".claude" / "agents").glob("*.md"), *(REPO / ".claude").glob("**/SKILL.md")]:
        text = definition.read_text(encoding="utf-8")
        assert text.startswith("---\n"), f"{definition}: frontmatter must start on line 1"
        header = text.split("---\n", 2)[1]
        assert "name:" in header and "description:" in header, definition


def test_no_secrets_or_private_files_are_tracked():
    sys.path.insert(0, str(GUARD.parent))
    try:
        import guard
    finally:
        sys.path.pop(0)
    tracked = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, timeout=30).stdout.decode().split("\0")
    assert tracked and tracked != [""], "тест запускается из Git-репозитория"
    for name in filter(None, tracked):
        assert not name.startswith(("inputs/", ".claude-profile/", "submission/", "artifacts/")), name
        assert Path(name).name != ".env", name
        path = REPO / name
        if path.is_file() and path.stat().st_size < 2_000_000:
            assert guard.find_secret(path.read_text(encoding="utf-8", errors="ignore")) is None, f"секрет в {name}"
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    assert "GEMINI_API_KEY=\n" in example
