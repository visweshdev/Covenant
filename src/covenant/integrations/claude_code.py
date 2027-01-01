"""Claude Code integration: turns Claude Code hook calls into Covenant events.

    SessionStart        start (or resume) a Covenant session; tell Claude the rules
    PreToolUse          deny commits/pushes that would break a rule, writes to protected
                        files, and anything that touches Covenant's own files
    PostToolUse         record edits, commands and passing test runs; report effects
    PostToolUseFailure  record failing commands and failing test runs
    Stop                task-end checkpoint: Claude can't finish while a rule is broken

The handler fails closed: if it crashes on PreToolUse, the tool call is denied.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from ..feedback import ViolationReport
from ..runtime import Runtime
from .hook_engine import (
    MAX_REASON,
    HookEngine,
    HookOutcome,
    NormalizedEvent,
    ToolKind,
    as_dict,
    git_actions,
    is_test_run,
)

FILE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
# Claude Code on Windows also has a PowerShell tool; it must get the same checks as Bash.
SHELL_TOOLS = {"Bash", "PowerShell"}
SHELL_MATCHER = "|".join(sorted(SHELL_TOOLS))
WEB_TOOLS = {"WebFetch", "WebSearch"}
TOOL_MATCHER = f"{SHELL_MATCHER}|Write|Edit|MultiEdit|NotebookEdit"
# Before a tool runs, web and MCP tools are checked too (network, SQL and budget rules).
PRE_MATCHER = f"{TOOL_MATCHER}|WebFetch|WebSearch|mcp__.*"

__all__ = [
    "FILE_TOOLS",
    "MAX_REASON",
    "PRE_MATCHER",
    "SHELL_MATCHER",
    "SHELL_TOOLS",
    "TOOL_MATCHER",
    "WEB_TOOLS",
    "ClaudeAdapter",
    "ClaudeCodeHook",
    "claude_version",
    "fast_hook_args",
    "git_actions",
    "hook_args",
    "hook_handler",
    "importable_outside_source",
    "install",
    "is_test_run",
    "run_hook",
]


def _classify_tool(name: str) -> ToolKind:
    if name in SHELL_TOOLS:
        return "shell"
    if name in FILE_TOOLS:
        return "file_write"
    if name in WEB_TOOLS:
        return "web"
    if name.startswith("mcp__"):
        return "mcp"
    return "other"


class ClaudeAdapter:
    name = "claude"
    label = "Claude Code"

    def config_paths(self, repo: Path) -> list[Path]:
        return [repo / ".claude" / "settings.local.json", repo / ".claude" / "settings.json"]

    def detect(self, repo: Path) -> bool:
        return (repo / ".claude").is_dir() or bool(shutil.which("claude"))

    def is_installed(self, repo: Path) -> bool:
        for path in self.config_paths(repo):
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8") or "{}")
            except (OSError, ValueError):
                continue
            hooks = data.get("hooks") if isinstance(data, dict) else None
            if isinstance(hooks, dict) and any(_is_ours_or_http(g) for groups in hooks.values() if isinstance(groups, list) for g in groups):
                return True
        return False

    def decode(self, payload: dict[str, Any]) -> NormalizedEvent | None:
        event = str(payload.get("hook_event_name") or "")
        agent = str(payload.get("covenant_agent") or "") if "covenant_agent" in payload else None
        tool_name = str(payload.get("tool_name") or "")
        tool_input = as_dict(payload.get("tool_input"))
        transcript = payload.get("transcript_path")
        usage = as_dict(payload.get("usage")) or None

        if event == "SessionStart":
            return NormalizedEvent(
                kind="session_start",
                session_id=payload.get("session_id"),
                source=str(payload.get("source") or "startup"),
                agent=agent,
            )
        if event == "PreToolUse":
            path = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
            return NormalizedEvent(
                kind="pre_tool",
                tool_kind=_classify_tool(tool_name),
                tool_name=tool_name,
                command=str(tool_input.get("command") or ""),
                file_paths=[path] if path else [],
                tool_input=tool_input,
                transcript_path=transcript,
                usage=usage,
                agent=agent,
                is_full_rewrite=(tool_name == "Write"),
            )
        if event in ("PostToolUse", "PostToolUseFailure"):
            path = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
            return NormalizedEvent(
                kind="post_tool",
                tool_kind=_classify_tool(tool_name),
                tool_name=tool_name,
                command=str(tool_input.get("command") or ""),
                file_paths=[path] if path else [],
                tool_input=tool_input,
                succeeded=(event == "PostToolUse"),
                transcript_path=transcript,
                usage=usage,
                agent=agent,
            )
        if event == "Stop":
            return NormalizedEvent(kind="stop", session_id=payload.get("session_id"), agent=agent)
        return None

    def encode(self, outcome: HookOutcome, raw_payload: dict[str, Any]) -> tuple[dict[str, Any], int]:
        if outcome.event_kind == "session_start":
            out: dict[str, Any] = {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": outcome.additional_context or "",
                }
            }
            if outcome.system_message:
                out["systemMessage"] = outcome.system_message
            return out, 0
        if outcome.event_kind == "pre_tool":
            if not outcome.allow:
                return ClaudeCodeHook._deny(outcome.block_reason or "Blocked by Covenant."), 0
            return {}, 0
        if outcome.event_kind == "post_tool":
            if not outcome.allow and outcome.block_reason:
                return {"decision": "block", "reason": outcome.block_reason}, 0
            if outcome.additional_context:
                return {
                    "hookSpecificOutput": {
                        "hookEventName": raw_payload.get("hook_event_name", "PostToolUse"),
                        "additionalContext": outcome.additional_context,
                    }
                }, 0
            return {}, 0
        if outcome.event_kind == "stop":
            if not outcome.allow and outcome.block_reason:
                return {"decision": "block", "reason": outcome.block_reason}, 0
            if outcome.system_message:
                return {"systemMessage": outcome.system_message}, 0
            return {}, 0
        return {}, 0

    def fail_closed_response(self, event_name: str, message: str) -> tuple[dict[str, Any], int]:
        if event_name == "PreToolUse":
            return ClaudeCodeHook._deny(message + " Failing closed; ask the human to check Covenant."), 0
        return {"systemMessage": message}, 0

    def install(self, repo: Path, state_dir: Path | None = None, *, local: bool = True, fast: bool = True) -> Path:
        target = repo / ".claude" / ("settings.local.json" if local else "settings.json")
        return install(repo, target, state_dir=state_dir, fast=fast)

    def uninstall(self, repo: Path) -> list[Path]:
        removed: list[Path] = []
        for path in self.config_paths(repo):
            if not path.is_file():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8") or "{}")
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or not isinstance(data.get("hooks"), dict):
                continue
            hooks = data["hooks"]
            changed = False
            for event in list(hooks):
                groups = hooks[event]
                if not isinstance(groups, list):
                    continue
                kept = [g for g in groups if not _is_ours_or_http(g)]
                if len(kept) != len(groups):
                    changed = True
                if kept:
                    hooks[event] = kept
                else:
                    del hooks[event]
            if not changed:
                continue
            if not hooks:
                del data["hooks"]
            if data:
                path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            else:
                path.unlink(missing_ok=True)
            removed.append(path)
        return removed


class ClaudeCodeHook:
    """Backward-compatible wrapper around `HookEngine` + `ClaudeAdapter`."""

    def __init__(self, runtime: Runtime):
        self.rt = runtime
        self.engine = HookEngine(runtime)
        self.controls = self.engine.controls
        self._adapter = ClaudeAdapter()

    def handle(self, payload: dict[str, Any]) -> dict[str, Any]:
        event = self._adapter.decode(payload)
        if event is None:
            return {}
        outcome = self.engine.handle(event)
        reply, _ = self._adapter.encode(outcome, payload)
        return reply

    def rules_summary(self) -> str:
        return self.engine.rules_summary()

    @staticmethod
    def _deny(reason: str) -> dict[str, Any]:
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": reason[:MAX_REASON],
            }
        }

    @staticmethod
    def _render(header: str, reports: list[ViolationReport]) -> str:
        return HookEngine.render(header, reports)


def run_hook(stdin_text: str, repo: Path | None, state_dir: str | None, covenant: str | None) -> tuple[dict[str, Any], int]:
    """Entry point for `covenant claude-hook`. Returns (json output, exit code)."""
    from .harnesses import run_harness_hook

    return run_harness_hook("claude", stdin_text, repo, state_dir, covenant)


# installation


def claude_version() -> tuple[int, ...] | None:
    exe = shutil.which("claude")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=20, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    return tuple(int(x) for x in m.groups()) if m else None


def importable_outside_source() -> bool:
    """Whether `python -m covenant` works from any folder (i.e. the package is installed)."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        result = subprocess.run([sys.executable, "-c", "import covenant"], cwd=tmp, env=env, capture_output=True, check=False)
    return result.returncode == 0


def _is_ours(group: dict[str, Any]) -> bool:
    def ours(h: dict[str, Any]) -> bool:
        text = " ".join([str(h.get("command", ""))] + [str(a) for a in h.get("args", [])])
        return ("claude-hook" in text or "agent-hook claude" in text or "--harness claude" in text) and "covenant" in text

    return any(ours(h) for h in group.get("hooks", []))


def _is_ours_or_http(group: dict[str, Any]) -> bool:
    if _is_ours(group):
        return True
    return any(
        h.get("type") == "http"
        and str(h.get("url", "")).endswith("/hook")
        and str(h.get("headers", {}).get("Authorization", "")).startswith("Bearer ")
        for h in group.get("hooks", [])
    )


def hook_args(repo: Path, state_dir: Path | None) -> list[str]:
    args = ["-m", "covenant", "--repo", repo.as_posix()]
    if state_dir:
        args += ["--state-dir", state_dir.as_posix()]
    return args + ["claude-hook"]


def fast_hook_args(repo: Path, state_dir: Path | None) -> list[str]:
    """Run the standard-library-only client (see `covenant.hookclient`), which forwards to a
    background daemon and falls back to the full hook when there is none."""
    from ..paths import default_state_dir

    client = Path(__file__).resolve().parent.parent / "hookclient.py"
    daemon = (state_dir or default_state_dir(repo)) / "daemon.json"
    args = ["-I", "-S", client.as_posix(), "--repo", repo.as_posix(), "--daemon-file", daemon.as_posix()]
    if state_dir:
        args += ["--state-dir", state_dir.as_posix()]
    return args + ["claude-hook"]


def hook_handler(repo: Path, state_dir: Path | None, fast: bool = True) -> dict[str, Any]:
    """The hook entry. Claude Code runs shell-form hooks in Git Bash or PowerShell, and a
    command that starts with a quoted path is a syntax error in PowerShell, so the
    interpreter path goes first unquoted. Paths with spaces need exec form instead."""
    python = Path(sys.executable).as_posix()
    args = fast_hook_args(repo, state_dir) if fast else hook_args(repo, state_dir)
    if fast or " " in python:  # exec form also skips starting a shell, which costs more than the hook
        return {"type": "command", "command": python, "args": args}
    quoted = " ".join(a if a.startswith("-") or a == "claude-hook" else f'"{a}"' for a in args)
    return {"type": "command", "command": f"{python} {quoted}"}


def install(repo: Path, settings_file: Path, state_dir: Path | None = None, on_failure_block: bool | None = None,
            fast: bool = True) -> Path:
    """Add Covenant's hooks to a Claude Code settings file, keeping everything else."""
    if on_failure_block is None:
        version = claude_version()
        on_failure_block = version is not None and version >= (2, 1, 295)
    data: dict[str, Any] = {}
    if settings_file.exists():
        data = json.loads(settings_file.read_text(encoding="utf-8") or "{}")
    hooks = data.setdefault("hooks", {})
    plan = [
        ("SessionStart", None),
        ("PreToolUse", PRE_MATCHER),
        ("PostToolUse", TOOL_MATCHER),
        ("PostToolUseFailure", SHELL_MATCHER),
        ("Stop", None),
    ]
    for event, matcher in plan:
        groups = [g for g in hooks.get(event, []) if not _is_ours(g)]
        handler: dict[str, Any] = {**hook_handler(repo, state_dir, fast), "timeout": 300}
        if on_failure_block and event == "PreToolUse":
            handler["onFailure"] = "block"
        group: dict[str, Any] = {"hooks": [handler]}
        if matcher:
            group["matcher"] = matcher
        groups.append(group)
        hooks[event] = groups
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return settings_file
