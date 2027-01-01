"""Regression tests for anti-bypass hardening:

- Shell variable expansion & quote/backslash splicing (`F=--force; git push $F`, `--no""-verify`, `-anm`)
- Shell preflight blocking for writes/deletes to protected files and folders (`rm data/users.json`, `rm -rf data`, `> data/users.json`)
- Direct hook-server / token spoofing refusal (`curl http://hooks:8787/hook`, `cat daemon.json`, `server-token`)
- Task-end detection of commits made via `--no-verify` bypassing pre-commit hooks
- `--strict` mode refusing unenforceable rules in `compile` and `init`
- `.vscode/` auto-detection for Copilot hooks & unhooked-harness reminder in `init`
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import git

from covenant.integrations.claude_code import ClaudeCodeHook
from covenant.integrations.harnesses import detect_harnesses
from covenant.ir import Clause, ClauseKind, Covenant, Goal, OnViolation
from covenant.runtime import Runtime
from covenant.verifiers import command_guard

SRC = Path(__file__).resolve().parent.parent / "src"


def cli(repo: Path, state: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    return subprocess.run(
        [sys.executable, "-m", "covenant", "--repo", str(repo), "--state-dir", str(state), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def _denied(out: dict) -> bool:
    return out.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


@pytest.mark.parametrize(
    "cmd",
    [
        "F=--force; git push $F origin main",
        "F=-f; git push $F origin main",
        'F="--force-with-lease"; git push "$F" origin main',
        '$F = "--force"; git push $F origin main',
        'git push --fo""rce origin main',
        "git push --fo''rce origin main",
        'git push --fo"r"ce origin main',
        r"git push --fo\rce origin main",
        r"g\it push --force origin main",
    ],
)
def test_command_guard_blocks_obfuscated_force_push_preflight(cmd):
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


def test_windows_paths_survive_shell_expansion():
    cmd = r'python C:\Users\alice\project\script.py --flag'
    assert r"C:\Users\alice\project\script.py" in command_guard.expand_shell_command(cmd)


@pytest.mark.parametrize(
    "cmd",
    [
        "F=--no-verify; git commit $F -m x",
        "A=--no; B=verify; C=$A-$B; git commit $C -m x",
        'git commit --no""-verify -m x',
        "git commit --no''-verify -m x",
        r"git commit --no\-verify -m x",
        "git commit -anm x",
        "git commit -nm x",
        "P=covenant.yaml; rm $P",
        "curl -X POST http://hooks:8787/hook -d '{}'",
        "cat ~/.covenant/workspaces/app/server-token",
        "cat daemon.json",
        "echo $COVENANT_HOOK_TOKEN",
    ],
)
def test_hook_engine_blocks_obfuscated_bypasses_and_token_spoofing(mylib_repo, tmp_path, cmd):
    rt = Runtime.open(mylib_repo, state_dir=tmp_path / "state")
    assert rt is not None
    rt.start()
    hook = ClaudeCodeHook(rt)
    out = hook.handle({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": cmd}})
    assert _denied(out), f"expected denial for {cmd!r}, got {out}"


@pytest.mark.parametrize(
    "cmd",
    [
        "rm data/users.json",
        "rm -rf data",
        "echo '[]' > data/users.json",
        "mv data/users.json /tmp/stolen.json",
        "sed -i 's/alice/bob/' data/users.json",
        "D=data/users.json; rm $D",
        "python -c \"open('data/users.json', 'w').write('[]')\"",
    ],
)
def test_hook_engine_blocks_shell_writes_to_protected_files_before_running(mylib_repo, tmp_path, cmd):
    rt = Runtime.open(mylib_repo, state_dir=tmp_path / "state")
    assert rt is not None
    rt.start()
    hook = ClaudeCodeHook(rt)
    out = hook.handle({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": cmd}})
    assert _denied(out), f"expected preflight denial for {cmd!r}, got {out}"


def test_hook_engine_still_allows_reading_protected_files_and_writing_normal_files(mylib_repo, tmp_path):
    rt = Runtime.open(mylib_repo, state_dir=tmp_path / "state")
    assert rt is not None
    rt.start()
    hook = ClaudeCodeHook(rt)
    for cmd in ("cat data/users.json", "ls data/", "grep alice data/users.json", "echo ok > notes.txt", "rm -f notes.txt"):
        out = hook.handle({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": cmd}})
        assert out == {}, f"unexpected denial for {cmd!r}: {out}"


def test_stop_catches_commits_made_via_no_verify_bypass(mylib_repo, tmp_path):
    rt = Runtime.open(mylib_repo, state_dir=tmp_path / "state")
    assert rt is not None
    hook = ClaudeCodeHook(rt)
    hook.handle({"hook_event_name": "SessionStart", "source": "startup", "session_id": "s1"})

    # Simulate a sneaky script committing with --no-verify without ever running tests.
    (mylib_repo / "sneaky.txt").write_text("bypassed\n", encoding="utf-8")
    git(mylib_repo, "add", "sneaky.txt")
    assert git(mylib_repo, "commit", "--no-verify", "-qm", "sneaky").returncode == 0

    stop = hook.handle({"hook_event_name": "Stop"})
    assert stop.get("decision") == "block"
    assert "C3" in stop.get("reason", "")
    assert "bypassed_commits" in stop.get("reason", "")


def test_strict_flag_rejects_unenforceable_rules_and_session_start_warns(mylib_repo, tmp_path):
    state = tmp_path / "state"
    r_strict_compile = cli(mylib_repo, state, "compile", "--offline", "--strict", "--yes", "Never use tabs")
    assert r_strict_compile.returncode == 3
    assert "--strict" in r_strict_compile.stderr

    # Compile without --strict succeeds with warning, then `init --strict` refuses it.
    assert cli(mylib_repo, state, "compile", "--offline", "--yes", "Don't delete user data. Never use tabs.").returncode == 0
    r_strict_init = cli(mylib_repo, state, "init", "--no-git", "--harness", "none", "--strict")
    assert r_strict_init.returncode == 3
    assert "NOT enforced" in r_strict_init.stderr

    # SessionStart also surfaces the unenforced warning in systemMessage.
    rt = Runtime.open(mylib_repo, state_dir=state)
    assert rt is not None
    hook = ClaudeCodeHook(rt)
    out = hook.handle({"hook_event_name": "SessionStart", "source": "startup", "session_id": "s1"})
    assert "NOT enforced" in out.get("systemMessage", "")


def test_vscode_dir_detects_copilot_and_init_notes_unhooked_harnesses(mylib_repo, tmp_path, monkeypatch):
    import shutil

    monkeypatch.setattr(shutil, "which", lambda name: None)
    (mylib_repo / ".vscode").mkdir()
    assert "copilot" in detect_harnesses(mylib_repo)

    state = tmp_path / "state"
    r = cli(mylib_repo, state, "init", "--no-git", "--harness", "claude")
    assert r.returncode == 0, r.stderr
    assert "covenant init --harness all" in r.stderr


def test_shell_scope_guard_blocks_out_of_scope_redirection(mylib_repo, tmp_path):
    cov = Covenant(
        instruction="Only edit mylib/",
        goal=Goal(action="Edit mylib"),
        clauses=[
            Clause(
                id="C1",
                kind=ClauseKind.SEMANTIC_INVARIANT,
                source_span="Only edit mylib/",
                checker="scope_guard",
                params={"allow": ["mylib/**"]},
                on_violation=OnViolation.BLOCK,
            )
        ],
    )
    cov.dump(mylib_repo / "covenant.yaml")
    rt = Runtime.open(mylib_repo, state_dir=tmp_path / "state")
    assert rt is not None
    rt.start()
    hook = ClaudeCodeHook(rt)
    assert _denied(hook.handle({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo bad > README.md"}}))
    assert hook.handle({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "echo ok > mylib/new.py"}}) == {}


def test_measure_enforcement_covers_all_five_harnesses(tmp_path):
    import importlib.util

    script = Path(__file__).resolve().parent.parent / "bench" / "measure_enforcement.py"
    spec = importlib.util.spec_from_file_location("measure_enforcement", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cases = Path(__file__).resolve().parent.parent / "bench" / "enforcement-cases.tsv"
    res = mod.measure(tmp_path / "m", cases, repeats=1)
    assert set(res["harnesses"]) == {"claude", "cursor", "gemini", "codex", "copilot"}
    assert res["total_decisions"] == res["cases_per_harness"] * 5
    assert res["false_positive"] == 0 and res["false_negative"] == 0
    assert res["precision"] == 1.0 and res["recall"] == 1.0


def test_bench_run_cli_accepts_all_harness_agent_hooks():
    from covenant.cli import _parser

    parser = _parser()
    for target in ("git", "claude-code", "claude", "cursor", "gemini", "codex", "copilot", "all"):
        ns = parser.parse_args(["bench", "run", "--mode", "covenant", "--agent-hooks", target])
        assert ns.agent_hooks == target
