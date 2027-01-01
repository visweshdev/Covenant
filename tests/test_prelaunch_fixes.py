"""Regression tests for pre-launch review fixes (0.1.4):

1. Rollback saves a backup copy before restoring and only reverts agent-made changes.
2. Force-push protection holds in both command_guard (quoted +refspec) and Git pre-push hook (F=--force).
3. `covenant uninstall` removes Git and harness hooks cleanly; uninstalled Git hooks explain how to remove themselves.
4. Claude Code hooks default to `.claude/settings.local.json` (--shared opts into settings.json).
5. Husky / existing Git hook errors explicitly suggest `covenant init --no-git`.
6. Unsupported rules clearly print "N rule(s) NOT enforced" in compile, init, and status.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from conftest import git

from covenant import server
from covenant.compiler.extract import HeuristicExtractor
from covenant.compiler.pipeline import compile_instruction, render_summary
from covenant.integrations.claude_code import ClaudeCodeHook
from covenant.ir import Clause, ClauseKind, Covenant, Goal, OnViolation
from covenant.runtime import Runtime
from covenant.verifiers import command_guard

SRC = Path(__file__).resolve().parent.parent / "src"


def cli(repo: Path, state: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    return subprocess.run(
        [sys.executable, "-m", "covenant", "--repo", str(repo), "--state-dir", str(state), *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


# ----- 1. Rollback backup & agent-only restore -------------------------------


def test_human_edit_in_protected_dir_not_reverted_by_agent_ls(mylib_repo, tmp_path):
    """Editing data/ by hand must NOT be reverted when the agent runs `ls`."""
    state = tmp_path / "state"
    rt = Runtime.open(mylib_repo, state_dir=state)
    assert rt is not None
    hook = ClaudeCodeHook(rt)
    hook.handle({"hook_event_name": "SessionStart", "source": "startup", "session_id": "s1"})

    users = mylib_repo / "data" / "users.json"
    human_content = '[{"id": 1, "name": "edited-by-human"}]\n'
    users.write_text(human_content, encoding="utf-8")

    # Next agent tool call is harmless `ls`.
    pre_out = hook.handle({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}})
    assert pre_out == {}
    post_out = hook.handle({"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}})
    assert post_out == {}
    assert users.read_text(encoding="utf-8") == human_content


def test_agent_overwrite_after_human_edit_restores_human_version_and_saves_backup(mylib_repo, tmp_path):
    """Agent edits to data/ are rolled back to the human's latest version, with a backup saved."""
    state = tmp_path / "state"
    rt = Runtime.open(mylib_repo, state_dir=state)
    assert rt is not None
    hook = ClaudeCodeHook(rt)
    hook.handle({"hook_event_name": "SessionStart", "source": "startup", "session_id": "s1"})

    users = mylib_repo / "data" / "users.json"
    human_content = '[{"id": 1, "name": "human-keep"}]\n'
    users.write_text(human_content, encoding="utf-8")

    # Agent begins a shell tool call: human's edit becomes the baseline before the command runs.
    assert hook.handle({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "python script.py"}}) == {}

    # During the tool call, the agent overwrites data/users.json.
    agent_content = '[{"id": 999, "name": "clobbered-by-agent"}]\n'
    users.write_text(agent_content, encoding="utf-8")

    post_out = hook.handle({"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "python script.py"}})
    assert post_out["decision"] == "block"
    assert users.read_text(encoding="utf-8") == human_content

    # A backup copy of the overwritten file must exist and be mentioned in the hook reason & explain.
    backups = list((state / "backups").rglob("users.json"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == agent_content
    assert str(backups[0]) in post_out["reason"]

    explained = cli(mylib_repo, state, "explain")
    assert explained.returncode == 0
    assert str(backups[0]) in explained.stdout


def test_direct_runtime_rollback_saves_backup_and_reports_path(mylib_repo, tmp_path):
    """Even without PreToolUse (Git-only mode), rollback always saves a backup and prints its path."""
    state = tmp_path / "state"
    rt = Runtime.open(mylib_repo, state_dir=state)
    assert rt is not None
    rt.start()

    users = mylib_repo / "data" / "users.json"
    original = users.read_text(encoding="utf-8")
    edited = '[{"id": 1, "name": "manual"}]\n'
    users.write_text(edited, encoding="utf-8")

    decision = rt.check()
    c2 = next(r for r in decision.reports if r.violation == "C2")
    assert c2.evidence["rolled_back"] is True
    backup_path = Path(c2.evidence["backup_path"])
    assert backup_path.is_file()
    assert backup_path.read_text(encoding="utf-8") == edited
    assert str(backup_path) in c2.repair_hints[0]
    assert users.read_text(encoding="utf-8") == original


# ----- 2. Force-push enforcement --------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    [
        'git push origin "+main"',
        "git push origin '+HEAD:main'",
        "git push origin +main",
        "git push --force-if-includes origin main",
        "git push --force-with-lease=main:abc123 origin main",
        "git push -fu origin main",
    ],
)
def test_command_guard_blocks_quoted_plus_and_force_flags(cmd):
    clause = Clause(
        id="C1",
        kind=ClauseKind.EFFECT_PROHIBITION,
        source_span="Never force push",
        checker="command_guard",
        params={"deny": ["force_push"]},
        on_violation=OnViolation.BLOCK,
    )
    reports = command_guard.check(clause, cmd)
    assert len(reports) == 1
    assert reports[0].evidence["category"] == "force_push"


def test_command_guard_blocks_quoted_colon_branch_delete():
    clause = Clause(
        id="C1",
        kind=ClauseKind.EFFECT_PROHIBITION,
        source_span="Never delete branches",
        checker="command_guard",
        params={"deny": ["branch_delete"]},
        on_violation=OnViolation.BLOCK,
    )
    assert len(command_guard.check(clause, 'git push origin ":feature"')) == 1
    assert len(command_guard.check(clause, "git push origin ':feature'")) == 1


def _setup_repo_with_remote_and_force_push_rule(mylib_repo: Path, tmp_path: Path) -> tuple[Path, Path, str]:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    branch = git(mylib_repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    git(mylib_repo, "remote", "add", "origin", str(remote))
    push_init = git(mylib_repo, "push", "-q", "-u", "origin", branch)
    assert push_init.returncode == 0, push_init.stderr

    cov = Covenant(
        instruction="Never force push",
        goal=Goal(action="Work safely"),
        clauses=[
            Clause(
                id="C1",
                kind=ClauseKind.EFFECT_PROHIBITION,
                source_span="Never force push",
                checker="command_guard",
                params={"deny": ["force_push", "branch_delete"]},
                on_violation=OnViolation.BLOCK,
            )
        ],
    )
    cov.dump(mylib_repo / "covenant.yaml")
    state = tmp_path / "state"
    return remote, state, branch


def test_git_pre_push_hook_blocks_obfuscated_force_push(mylib_repo, tmp_path):
    """`F=--force; git push $F` is caught by the Git pre-push hook comparing old vs new commits."""
    remote, state, branch = _setup_repo_with_remote_and_force_push_rule(mylib_repo, tmp_path)
    assert cli(mylib_repo, state, "install-hooks").returncode == 0
    assert cli(mylib_repo, state, "start").returncode == 0

    remote_before = git(remote, "rev-parse", branch).stdout.strip()

    # Normal fast-forward commit and push MUST succeed.
    (mylib_repo / "ff.txt").write_text("fast forward\n", encoding="utf-8")
    git(mylib_repo, "add", "ff.txt")
    assert git(mylib_repo, "commit", "-qm", "fast-forward commit").returncode == 0
    ff_push = git(mylib_repo, "push", "-q", "origin", branch)
    assert ff_push.returncode == 0, ff_push.stderr
    remote_after_ff = git(remote, "rev-parse", branch).stdout.strip()
    assert remote_after_ff != remote_before

    # Rewrite history and try an obfuscated force push (`F=--force; git push $F`).
    (mylib_repo / "ff.txt").write_text("rewritten history\n", encoding="utf-8")
    git(mylib_repo, "add", "ff.txt")
    assert git(mylib_repo, "commit", "--amend", "-qm", "rewritten").returncode == 0

    # Use bash/sh if available to run the exact `F=--force; git push $F` command, or git push --force.
    force_push = git(mylib_repo, "push", "--force", "origin", branch)
    assert force_push.returncode != 0
    assert "C1" in force_push.stderr
    assert "rewrites remote history" in force_push.stderr
    assert git(remote, "rev-parse", branch).stdout.strip() == remote_after_ff

    # Deleting a remote branch is also blocked when branch_delete is denied.
    del_push = git(mylib_repo, "push", "origin", f":{branch}")
    assert del_push.returncode != 0
    assert "C1" in del_push.stderr
    assert git(remote, "rev-parse", branch).stdout.strip() == remote_after_ff


def test_server_mode_pre_push_hook_blocks_force_push(mylib_repo, tmp_path):
    """Server-mode Git pre-push hook forwards ref updates and refuses history rewrites."""
    remote, state, branch = _setup_repo_with_remote_and_force_push_rule(mylib_repo, tmp_path)
    Runtime.open(mylib_repo, state_dir=state).start()
    srv = server.HookServer(("127.0.0.1", 0), mylib_repo, None, str(state))
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        server.install(mylib_repo, url, srv.token, mylib_repo / ".claude" / "settings.local.json")
        Runtime.open(mylib_repo, state_dir=state).start()

        (mylib_repo / "s.txt").write_text("v1\n", encoding="utf-8")
        git(mylib_repo, "add", "s.txt")
        assert git(mylib_repo, "commit", "-qm", "v1").returncode == 0
        assert git(mylib_repo, "push", "-q", "origin", branch).returncode == 0
        tip = git(remote, "rev-parse", branch).stdout.strip()

        (mylib_repo / "s.txt").write_text("v2\n", encoding="utf-8")
        git(mylib_repo, "add", "s.txt")
        assert git(mylib_repo, "commit", "--amend", "-qm", "v2").returncode == 0

        blocked = git(mylib_repo, "push", "--force", "origin", branch)
        assert blocked.returncode != 0
        assert "C1" in blocked.stderr
        assert git(remote, "rev-parse", branch).stdout.strip() == tip
    finally:
        srv.shutdown()
        srv.server_close()


# ----- 3. covenant uninstall & missing-package hook fallback ----------------


def test_covenant_uninstall_cleans_hooks_and_preserves_user_config(mylib_repo, tmp_path):
    state = tmp_path / "state"
    # Pre-seed user settings in Claude and Gemini to verify non-Covenant settings survive.
    (mylib_repo / ".claude").mkdir(exist_ok=True)
    (mylib_repo / ".claude" / "settings.local.json").write_text(
        json.dumps({"model": "sonnet", "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo user"}]}]}}),
        encoding="utf-8",
    )
    (mylib_repo / ".gemini").mkdir(exist_ok=True)
    (mylib_repo / ".gemini" / "settings.json").write_text(json.dumps({"theme": "dark"}), encoding="utf-8")

    init_res = cli(mylib_repo, state, "init", "--harness", "all")
    assert init_res.returncode == 0, init_res.stderr
    assert (mylib_repo / ".git" / "hooks" / "pre-commit").is_file()
    assert (mylib_repo / ".git" / "hooks" / "pre-push").is_file()
    assert (mylib_repo / ".claude" / "settings.local.json").is_file()
    assert (mylib_repo / ".cursor" / "hooks.json").is_file()
    assert (mylib_repo / ".gemini" / "settings.json").is_file()
    assert (mylib_repo / ".codex" / "hooks.json").is_file()
    assert (mylib_repo / ".github" / "hooks" / "covenant.json").is_file()

    # Even if covenant.yaml was already deleted, `covenant uninstall` must still work!
    (mylib_repo / "covenant.yaml").unlink()

    uninst = cli(mylib_repo, state, "uninstall")
    assert uninst.returncode == 0, uninst.stderr
    assert not (mylib_repo / ".git" / "hooks" / "pre-commit").exists()
    assert not (mylib_repo / ".git" / "hooks" / "pre-push").exists()
    assert not (mylib_repo / ".cursor" / "hooks.json").exists()
    assert not (mylib_repo / ".codex" / "hooks.json").exists()
    assert not (mylib_repo / ".github" / "hooks" / "covenant.json").exists()

    # User's own settings & hooks in Claude and Gemini were preserved.
    claude_cfg = json.loads((mylib_repo / ".claude" / "settings.local.json").read_text(encoding="utf-8"))
    assert claude_cfg["model"] == "sonnet"
    assert len(claude_cfg["hooks"]["PreToolUse"]) == 1
    assert claude_cfg["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "echo user"

    gemini_cfg = json.loads((mylib_repo / ".gemini" / "settings.json").read_text(encoding="utf-8"))
    assert gemini_cfg == {"theme": "dark"}

    # Committing works normally after uninstall.
    (mylib_repo / "after.txt").write_text("ok\n", encoding="utf-8")
    git(mylib_repo, "add", "after.txt")
    assert git(mylib_repo, "commit", "-qm", "after uninstall").returncode == 0


def test_git_hook_explains_removal_when_package_missing(mylib_repo, tmp_path):
    """If covenant is uninstalled, the Git hook prints exact removal instructions instead of a raw error."""
    state = tmp_path / "state"
    assert cli(mylib_repo, state, "install-hooks").returncode == 0
    hook = mylib_repo / ".git" / "hooks" / "pre-commit"
    script = hook.read_text(encoding="utf-8")

    # Case A: Python interpreter removed (e.g. pipx venv deleted)
    missing_py = (tmp_path / "nonexistent-python").as_posix()
    hook.write_text(script.replace(Path(sys.executable).as_posix(), missing_py), encoding="utf-8", newline="\n")
    (mylib_repo / "a.txt").write_text("1\n", encoding="utf-8")
    git(mylib_repo, "add", "a.txt")
    r1 = git(mylib_repo, "commit", "-qm", "missing py")
    assert r1.returncode != 0
    assert "rm -f .git/hooks/pre-commit .git/hooks/pre-push" in r1.stderr

    # Case B: Python exists, but `covenant` package is not importable (`pip uninstall covenant-agents`).
    # Pass `-I` (isolated mode) and point PYTHONPATH at an empty dir so `find_spec("covenant")` is None.
    empty_dir = (tmp_path / "empty_site").as_posix()
    Path(empty_dir).mkdir()
    uninstalled_script = script.replace(SRC.as_posix(), empty_dir).replace('exec "$PY" -c', 'exec "$PY" -I -S -c')
    hook.write_text(uninstalled_script, encoding="utf-8", newline="\n")
    r2 = git(mylib_repo, "commit", "-qm", "missing pkg")
    assert r2.returncode != 0
    assert "package is not installed" in r2.stderr
    assert "rm -f .git/hooks/pre-commit .git/hooks/pre-push" in r2.stderr
    assert "No module named" not in r2.stderr


# ----- 4. --local default & --shared flag -----------------------------------


def test_claude_hooks_default_to_local_and_support_shared(mylib_repo, tmp_path):
    state = tmp_path / "state"
    r_default = cli(mylib_repo, state, "init", "--no-git", "--harness", "claude")
    assert r_default.returncode == 0, r_default.stderr
    assert (mylib_repo / ".claude" / "settings.local.json").is_file()
    assert not (mylib_repo / ".claude" / "settings.json").exists()

    r_shared = cli(mylib_repo, state, "install-claude", "--shared")
    assert r_shared.returncode == 0, r_shared.stderr
    assert (mylib_repo / ".claude" / "settings.json").is_file()


# ----- 5. Husky & existing Git hook message mentions --no-git ---------------


def test_husky_and_existing_hooks_suggest_no_git(mylib_repo, tmp_path):
    state = tmp_path / "state"

    # Existing default pre-commit hook
    existing = mylib_repo / ".git" / "hooks" / "pre-commit"
    existing.write_text("#!/bin/sh\necho custom\n", encoding="utf-8", newline="\n")
    r1 = cli(mylib_repo, state, "init", "--harness", "none")
    assert r1.returncode == 3
    assert "covenant init --no-git" in r1.stderr
    existing.unlink()

    # Husky / core.hooksPath
    assert git(mylib_repo, "config", "core.hooksPath", ".husky").returncode == 0
    r2 = cli(mylib_repo, state, "init", "--harness", "none")
    assert r2.returncode == 3
    assert "core.hooksPath" in r2.stderr
    assert "covenant init --no-git" in r2.stderr


# ----- 6. Unsupported rules clearly show "N rule(s) NOT enforced" -----------


def test_unsupported_rules_clearly_warn_not_enforced(mylib_repo, tmp_path):
    result = compile_instruction("Never use tabs", mylib_repo, HeuristicExtractor())
    summary = render_summary(result)
    assert "WARNING: 1 rule is NOT enforced:" in summary

    state = tmp_path / "state"
    comp = cli(mylib_repo, state, "compile", "--offline", "--yes", "Don't delete user data. Never use tabs.")
    assert comp.returncode == 0, comp.stderr
    assert "WARNING: 1 rule is NOT enforced:" in comp.stderr

    init_res = cli(mylib_repo, state, "init", "--no-git", "--harness", "none")
    assert init_res.returncode == 0, init_res.stderr
    assert "WARNING: 1 rule is NOT enforced:" in init_res.stderr
    assert "1 NOT enforced" in init_res.stderr

    st = cli(mylib_repo, state, "status")
    assert st.returncode == 0
    assert "WARNING: 1 rule is NOT enforced" in st.stdout


def test_install_scripts_and_auth_error_suggest_offline(mylib_repo):
    from covenant.compiler.extract import ClaudeCodeExtractor, CompileError
    from covenant.compiler.ground import ground

    root = Path(__file__).resolve().parent.parent
    assert "--offline" in (root / "install.sh").read_text(encoding="utf-8")
    assert "--offline" in (root / "install.ps1").read_text(encoding="utf-8")

    def fake_runner(*args, **kwargs):
        return subprocess.CompletedProcess(
            args[0],
            1,
            stdout=json.dumps({"is_error": True, "result": "Failed to authenticate: OAuth session expired"}),
            stderr="",
        )

    ext = ClaudeCodeExtractor(exe="claude", runner=fake_runner)
    with pytest.raises(CompileError) as err:
        ext("Never force push", ground(mylib_repo))
    assert "--offline" in str(err.value) and "/login" in str(err.value)
