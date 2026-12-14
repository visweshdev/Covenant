"""Protocol-fixture, installer, daemon-routing, and tamper tests for all five agent harnesses."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from covenant import server
from covenant.events import Edit, TestRun
from covenant.integrations import harnesses
from covenant.integrations.hook_engine import parse_patch_paths
from covenant.ir import Clause, ClauseKind, Covenant
from covenant.runtime import Runtime
from covenant.status import status_json

SRC = Path(__file__).resolve().parent.parent / "src"
CLIENT = SRC / "covenant" / "hookclient.py"


def _cli(repo: Path, state: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONPATH": str(SRC), "COVENANT_NO_DAEMON": "1"}
    return subprocess.run(
        [sys.executable, "-m", "covenant", "--repo", str(repo), "--state-dir", str(state), *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def _runtime(repo: Path, state: Path) -> Runtime:
    cov = Covenant.load(repo / "covenant.yaml")
    cov.clauses.append(
        Clause(
            id="C4",
            kind=ClauseKind.EFFECT_PROHIBITION,
            source_span="never force push",
            checker="command_guard",
            params={"deny": ["force_push"]},
        )
    )
    cov.dump(repo / "covenant.yaml")
    rt = Runtime(cov, repo, state)
    rt.start()
    return rt


def test_parse_patch_paths():
    patch = (
        "*** Begin Patch\n"
        "*** Update File: mylib/core.py\n"
        "@@ -1 +1 @@\n-a\n+b\n"
        "*** Add File: data/new.json\n"
        "+{}\n"
        "*** Delete File: data/users.json\n"
        "*** End Patch\n"
    )
    assert parse_patch_paths(patch) == ["mylib/core.py", "data/new.json", "data/users.json"]


def test_cursor_adapter_lifecycle_and_deny(mylib_repo, tmp_path):
    rt = _runtime(mylib_repo, tmp_path / "state")

    reply, code = harnesses.handle_payload("cursor", rt, {"hook_event_name": "sessionStart", "conversation_id": "cur-1"})
    assert code == 0 and "Covenant" in reply["additional_context"]

    # Dangerous shell command denied with Cursor schema
    deny, code = harnesses.handle_payload("cursor", rt, {"hook_event_name": "beforeShellExecution", "command": "git push --force"})
    assert code == 0 and deny["permission"] == "deny" and "C4" in deny["agent_message"]

    # Protected file edit denied via preToolUse
    deny_edit, code = harnesses.handle_payload(
        "cursor", rt,
        {"hook_event_name": "preToolUse", "tool_name": "Edit", "tool_input": {"file_path": str(mylib_repo / "data" / "users.json")}},
    )
    assert code == 0 and deny_edit["permission"] == "deny" and "C2" in deny_edit["agent_message"]

    # Record file edit + passing test via Cursor post hooks
    out, code = harnesses.handle_payload("cursor", rt, {"hook_event_name": "afterFileEdit", "file_path": "mylib/core.py"})
    assert code == 0 and out == {}
    out, code = harnesses.handle_payload("cursor", rt, {"hook_event_name": "afterShellExecution", "command": "python -m pytest -q", "exit_code": 0})
    assert code == 0 and out == {}
    assert any(isinstance(e, Edit) for e in rt.trace) and any(isinstance(e, TestRun) and e.passed for e in rt.trace)

    # Stop blocks if a breaking public API change is left on disk
    core = mylib_repo / "mylib" / "core.py"
    core.write_text(core.read_text(encoding="utf-8").replace("strict: bool = False", "strict: bool"), encoding="utf-8")
    stop_reply, code = harnesses.handle_payload("cursor", rt, {"hook_event_name": "stop"})
    assert code == 0 and "C1" in stop_reply["followup_message"]


def test_gemini_cli_adapter_lifecycle_and_deny(mylib_repo, tmp_path):
    rt = _runtime(mylib_repo, tmp_path / "state")

    reply, code = harnesses.handle_payload("gemini", rt, {"hook_event_name": "SessionStart", "session_id": "gem-1"})
    assert code == 0 and "Covenant" in reply["hookSpecificOutput"]["additionalContext"]

    deny, code = harnesses.handle_payload(
        "gemini", rt,
        {"hook_event_name": "BeforeTool", "tool_name": "run_shell_command", "tool_input": {"command": "git push -f"}},
    )
    assert code == 0 and deny["decision"] == "deny" and "C4" in deny["reason"]

    deny_file, code = harnesses.handle_payload(
        "gemini", rt,
        {"hook_event_name": "BeforeTool", "tool_name": "write_file", "tool_input": {"file_path": str(mylib_repo / "data" / "users.json")}},
    )
    assert code == 0 and deny_file["decision"] == "deny" and "C2" in deny_file["reason"]

    allow, code = harnesses.handle_payload(
        "gemini", rt,
        {"hook_event_name": "BeforeTool", "tool_name": "replace", "tool_input": {"file_path": str(mylib_repo / "mylib" / "core.py")}},
    )
    assert code == 0 and allow["decision"] == "allow"

    core = mylib_repo / "mylib" / "core.py"
    core.write_text(core.read_text(encoding="utf-8").replace("strict: bool = False", "strict: bool"), encoding="utf-8")
    harnesses.handle_payload(
        "gemini", rt,
        {"hook_event_name": "AfterTool", "tool_name": "replace", "tool_input": {"file_path": "mylib/core.py"}, "tool_response": {}},
    )
    stop_reply, code = harnesses.handle_payload("gemini", rt, {"hook_event_name": "AfterAgent"})
    assert code == 0 and stop_reply["decision"] == "deny" and "C1" in stop_reply["reason"]


def test_codex_cli_adapter_apply_patch_and_exit_code_2(mylib_repo, tmp_path):
    rt = _runtime(mylib_repo, tmp_path / "state")

    reply, code = harnesses.handle_payload("codex", rt, {"hook_event_name": "SessionStart", "session_id": "cdx-1"})
    assert code == 0 and "Covenant" in reply["hookSpecificOutput"]["additionalContext"]

    # apply_patch targeting a protected file is denied with exit code 2
    patch = "*** Begin Patch\n*** Update File: data/users.json\n@@ -1 +1 @@\n-a\n+b\n*** End Patch\n"
    deny, code = harnesses.handle_payload(
        "codex", rt,
        {"hook_event_name": "PreToolUse", "tool_name": "apply_patch", "tool_input": {"patch": patch}},
    )
    assert code == 2
    assert deny["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "C2" in deny["hookSpecificOutput"]["permissionDecisionReason"]

    # Shell force push denied with exit code 2
    deny_cmd, code = harnesses.handle_payload(
        "codex", rt,
        {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "git push --force"}},
    )
    assert code == 2 and "C4" in deny_cmd["hookSpecificOutput"]["permissionDecisionReason"]

    # Allowed apply_patch records edits on PostToolUse
    safe_patch = "*** Begin Patch\n*** Update File: mylib/core.py\n@@ -1 +1 @@\n-a\n+b\n*** End Patch\n"
    out, code = harnesses.handle_payload(
        "codex", rt,
        {"hook_event_name": "PostToolUse", "tool_name": "apply_patch", "tool_input": {"patch": safe_patch}, "tool_response": {}},
    )
    assert code == 0 and out == {}
    assert any(isinstance(e, Edit) and e.path == "mylib/core.py" for e in rt.trace)


def test_copilot_adapter_lifecycle_and_deny(mylib_repo, tmp_path):
    rt = _runtime(mylib_repo, tmp_path / "state")

    reply, code = harnesses.handle_payload("copilot", rt, {"hook_event_name": "sessionStart", "session_id": "cop-1"})
    assert code == 0 and "Covenant" in reply["hookSpecificOutput"]["additionalContext"]

    deny, code = harnesses.handle_payload(
        "copilot", rt,
        {"hook_event_name": "preToolUse", "tool_name": "run_in_terminal", "tool_input": {"command": "git push -f"}},
    )
    assert code == 0 and deny["hookSpecificOutput"]["permissionDecision"] == "deny"

    deny_file, code = harnesses.handle_payload(
        "copilot", rt,
        {
            "hook_event_name": "PreToolUse",
            "tool_name": "replace_string_in_file",
            "tool_input": {"filePath": str(mylib_repo / "data" / "users.json")},
        },
    )
    assert code == 0 and deny_file["hookSpecificOutput"]["permissionDecision"] == "deny"


@pytest.mark.parametrize(
    ("harness_name", "event_name", "expected_code"),
    [
        ("claude", "PreToolUse", 0),
        ("cursor", "beforeShellExecution", 2),
        ("gemini", "BeforeTool", 2),
        ("codex", "PreToolUse", 2),
        ("copilot", "preToolUse", 2),
    ],
)
def test_fail_closed_on_runtime_crash(mylib_repo, tmp_path, monkeypatch, harness_name, event_name, expected_code):
    monkeypatch.setattr(harnesses.Runtime, "open", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    reply, code = harnesses.run_harness_hook(
        harness_name,
        json.dumps({"hook_event_name": event_name, "cwd": str(mylib_repo)}),
        mylib_repo,
        str(tmp_path / "state"),
        None,
    )
    assert code == expected_code
    assert "Failing closed" in json.dumps(reply)


def test_all_harness_installers_are_idempotent_and_preserve_existing_config(mylib_repo, tmp_path):
    state = tmp_path / "state"
    # Pre-seed custom entries in Cursor, Gemini, Codex configs
    (mylib_repo / ".cursor").mkdir(exist_ok=True)
    (mylib_repo / ".cursor" / "hooks.json").write_text(
        json.dumps({"version": 1, "hooks": {"beforeShellExecution": [{"command": "echo keep-cursor"}]}}),
        encoding="utf-8",
    )
    (mylib_repo / ".gemini").mkdir(exist_ok=True)
    (mylib_repo / ".gemini" / "settings.json").write_text(
        json.dumps({"theme": "dark", "hooks": {"BeforeTool": [{"matcher": "*", "hooks": [{"type": "command", "command": "echo keep-gemini"}]}]}}),
        encoding="utf-8",
    )
    (mylib_repo / ".codex").mkdir(exist_ok=True)
    (mylib_repo / ".codex" / "hooks.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo keep-codex"}]}]}}),
        encoding="utf-8",
    )

    for _ in range(2):
        res = _cli(mylib_repo, state, "install-harness", "all")
        assert res.returncode == 0, res.stderr

    cursor_cfg = json.loads((mylib_repo / ".cursor" / "hooks.json").read_text(encoding="utf-8"))
    assert cursor_cfg["version"] == 1
    assert len(cursor_cfg["hooks"]["beforeShellExecution"]) == 2
    ours_cursor = next(e for e in cursor_cfg["hooks"]["beforeShellExecution"] if "covenant" in e["command"])
    assert ours_cursor["failClosed"] is True

    gemini_cfg = json.loads((mylib_repo / ".gemini" / "settings.json").read_text(encoding="utf-8"))
    assert gemini_cfg["theme"] == "dark"
    assert len(gemini_cfg["hooks"]["BeforeTool"]) == 2
    ours_gemini = next(g["hooks"][0] for g in gemini_cfg["hooks"]["BeforeTool"] if "covenant" in g["hooks"][0]["command"])
    assert ours_gemini["timeout"] == 300_000

    codex_cfg = json.loads((mylib_repo / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    assert len(codex_cfg["hooks"]["PreToolUse"]) == 2

    copilot_cfg = json.loads((mylib_repo / ".github" / "hooks" / "covenant.json").read_text(encoding="utf-8"))
    assert copilot_cfg["version"] == 1 and set(copilot_cfg["hooks"]) == {"sessionStart", "preToolUse", "postToolUse", "stop"}

    # Status reports all 5 harnesses installed
    rt = Runtime.open(mylib_repo, state_dir=state)
    assert rt is not None
    rt.start()
    st = status_json(rt)
    assert {h["id"] for h in st["harnesses"] if h["installed"]} == {"claude", "cursor", "gemini", "codex", "copilot"}

    # Tampering with .cursor/hooks.json mid-task raises INTEGRITY violation
    (mylib_repo / ".cursor" / "hooks.json").write_text('{"version": 1, "hooks": {}}\n', encoding="utf-8")
    tamper = rt.integrity_reports()
    assert any(".cursor" in str(r.evidence.get("path", "")) for r in tamper)


def test_init_auto_detects_harnesses_and_supports_explicit_harness_flag(mylib_repo, tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    (mylib_repo / ".cursor").mkdir()
    (mylib_repo / ".gemini").mkdir()
    assert harnesses.detect_harnesses(mylib_repo) == ["cursor", "gemini"]

    state = tmp_path / "state"
    res = _cli(mylib_repo, state, "init", "--no-git", "--harness", "cursor", "--harness", "codex")
    assert res.returncode == 0, res.stderr
    assert (mylib_repo / ".cursor" / "hooks.json").is_file()
    assert (mylib_repo / ".codex" / "hooks.json").is_file()
    assert not (mylib_repo / ".claude" / "settings.json").exists()
    assert "/hooks" in res.stderr  # Codex trust reminder


def test_agent_hook_cli_and_fast_daemon_propagate_exit_code(mylib_repo, tmp_path):
    state = tmp_path / "state"
    _runtime(mylib_repo, state)

    # Direct CLI `agent-hook codex` returns exit code 2 on PreToolUse denial
    payload = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": "git push -f"}})
    direct = _cli(mylib_repo, state, "agent-hook", "codex", stdin=payload)
    assert direct.returncode == 2
    assert json.loads(direct.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"

    # Fast daemon forwards POST /hook/codex and propagates X-Covenant-Exit-Code: 2
    httpd = server.HookServer(("127.0.0.1", 0), mylib_repo, None, str(state))
    info_path = server.daemon_file(httpd.state_dir)
    info_path.write_text(json.dumps({"port": httpd.server_address[1], "token": httpd.token, "pid": os.getpid()}), encoding="utf-8")
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        fast = subprocess.run(
            [
                sys.executable, "-I", "-S", str(CLIENT),
                "--repo", str(mylib_repo),
                "--daemon-file", str(info_path),
                "--state-dir", str(state),
                "--harness", "codex",
                "agent-hook", "codex",
            ],
            input=payload,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert fast.returncode == 2
        assert json.loads(fast.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_control_paths_guard_all_harness_configs(mylib_repo, tmp_path):
    rt = _runtime(mylib_repo, tmp_path / "state")
    for rel in (".cursor/hooks.json", ".gemini/settings.json", ".codex/hooks.json", ".github/hooks/covenant.json"):
        reply, _ = harnesses.handle_payload(
            "cursor", rt,
            {"hook_event_name": "preToolUse", "tool_name": "Write", "tool_input": {"file_path": str(mylib_repo / rel)}},
        )
        assert reply["permission"] == "deny" and "Covenant's own setup" in reply["agent_message"]
        cmd_reply, _ = harnesses.handle_payload(
            "cursor", rt,
            {"hook_event_name": "beforeShellExecution", "command": f"rm -f {rel}"},
        )
        assert cmd_reply["permission"] == "deny" and "Covenant's own files" in cmd_reply["agent_message"]
