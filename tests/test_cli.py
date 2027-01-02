import json
import os
import subprocess
import sys
from pathlib import Path

from conftest import git

SRC = Path(__file__).resolve().parent.parent / "src"


def cli(repo, state, *args):
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    return subprocess.run(
        [sys.executable, "-m", "covenant", "--repo", str(repo), "--state-dir", str(state), *args],
        capture_output=True, text=True, env=env,
        check=False,
    )


def test_validate(mylib_repo, tmp_path):
    result = cli(mylib_repo, tmp_path / "state", "validate")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "0 errors" in result.stdout


def test_record_returns_json_and_exit_code(mylib_repo, tmp_path):
    state = tmp_path / "state"
    assert cli(mylib_repo, state, "start").returncode == 0
    assert cli(mylib_repo, state, "record", "edit", "mylib/core.py").returncode == 0
    result = cli(mylib_repo, state, "record", "commit")
    assert result.returncode == 1
    decision = json.loads(result.stdout)
    assert decision["allowed"] is False
    assert decision["reports"][0]["violation"] == "C3"


def test_git_hook_blocks_untested_commit(mylib_repo, tmp_path):
    state = tmp_path / "state"
    assert cli(mylib_repo, state, "install-hooks").returncode == 0
    assert cli(mylib_repo, state, "start").returncode == 0

    readme = mylib_repo / "README.md"
    readme.write_text("notes\n")
    cli(mylib_repo, state, "record", "edit", "README.md")
    git(mylib_repo, "add", "README.md")

    blocked = git(mylib_repo, "commit", "-qm", "untested")
    assert blocked.returncode != 0
    assert "C3" in blocked.stderr

    assert cli(mylib_repo, state, "test").returncode == 0
    ok = git(mylib_repo, "commit", "-qm", "tested")
    assert ok.returncode == 0, ok.stderr


def test_committing_only_setup_files_needs_no_tests(mylib_repo, tmp_path):
    state = tmp_path / "state"
    assert cli(mylib_repo, state, "install-hooks").returncode == 0
    assert cli(mylib_repo, state, "install-claude").returncode == 0
    assert cli(mylib_repo, state, "start").returncode == 0
    git(mylib_repo, "add", ".claude/settings.local.json")
    setup = git(mylib_repo, "commit", "-qm", "add covenant hooks")
    assert setup.returncode == 0, setup.stderr
    (mylib_repo / "notes.txt").write_text("x\n")
    git(mylib_repo, "add", "notes.txt")
    assert git(mylib_repo, "commit", "-qm", "work").returncode != 0  # ordinary commits still need tests


def test_install_hooks_preserves_custom_hook_manager(mylib_repo, tmp_path):
    assert git(mylib_repo, "config", "core.hooksPath", ".hooks").returncode == 0
    hook = mylib_repo / ".hooks" / "pre-commit"
    hook.parent.mkdir()
    original = b"#!/bin/sh\nexit 0\n"
    hook.write_bytes(original)
    result = cli(mylib_repo, tmp_path / "state", "install-hooks")
    assert result.returncode == 3 and "core.hooksPath" in result.stderr
    assert hook.read_bytes() == original
    assert not (mylib_repo / ".git" / "hooks" / "pre-commit").exists()


def test_status_and_compile_json(mylib_repo, tmp_path):
    state = tmp_path / "state"
    assert cli(mylib_repo, state, "start").returncode == 0
    r = cli(mylib_repo, state, "status", "--format", "json")
    data = json.loads(r.stdout)
    assert [c["id"] for c in data["clauses"]] == ["C1", "C2", "C3"]
    assert data["protected"][0]["paths"][0] == "data/**"
    assert data["test_commands"] == ["python -m pytest -q"] and data["has_session"]
    r = cli(mylib_repo, state, "check", "--preview")
    assert r.returncode == 1 and json.loads(r.stdout)["reports"][0]["violation"] == "C3"
    r = cli(mylib_repo, state, "compile", "Fix the bug, but don't delete user data", "--offline", "--dry-run", "--format", "json")
    out = json.loads(r.stdout)
    assert out["covenant"]["clauses"][0]["checker"] == "effect_monitor" and "covenant:" in out["yaml"]


def test_suggest_json(mylib_repo, tmp_path):
    state = tmp_path / "state"
    r = cli(mylib_repo, state, "suggest", "--format", "json")
    assert r.returncode == 0 and json.loads(r.stdout) == []  # nothing found is still valid JSON
    git(mylib_repo, "commit", "-q", "--allow-empty", "-m", "remove leaked token")
    sha = git(mylib_repo, "log", "-1", "--format=%h").stdout.strip()
    r = cli(mylib_repo, state, "suggest", "--format", "json")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [{
        "rule": "Don't commit secrets or API keys",
        "why": "secrets had to be removed or rotated",
        "evidence": [f"{sha} remove leaked token"],
        "score": 1,
    }]
    assert "covenant amend" in cli(mylib_repo, state, "suggest").stdout  # text stays the default


def test_versions_stay_in_sync():
    import tomllib

    from covenant import __version__

    root = Path(__file__).resolve().parent.parent
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    ext_pkg = json.loads((root / "vscode-extension" / "package.json").read_text(encoding="utf-8"))["version"]
    assert __version__ == pyproject == ext_pkg
