"""Cursor native hooks adapter (`.cursor/hooks.json`).

Cursor's lifecycle hooks execute external commands receiving JSON on stdin and returning
JSON on stdout (with exit code 2 as an immediate block). Pre-execution hooks are installed
with `failClosed: true` so crashes or timeouts refuse the action rather than failing open.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .hook_engine import MAX_REASON, HookOutcome, NormalizedEvent, ToolKind, as_dict

_SHELL_TOOLS = {"Shell", "shell", "Bash", "bash", "run_terminal_cmd", "terminal"}
_FILE_TOOLS = {"Write", "Edit", "MultiEdit", "write_file", "edit_file", "StrReplace", "Delete"}
_WEB_TOOLS = {"WebFetch", "WebSearch", "web_fetch", "web_search"}


def _agent_field(payload: dict[str, Any]) -> str | None:
    return str(payload.get("covenant_agent") or "") if "covenant_agent" in payload else None


def _classify_tool(name: str) -> ToolKind:
    if name in _SHELL_TOOLS:
        return "shell"
    if name in _FILE_TOOLS:
        return "file_write"
    if name in _WEB_TOOLS:
        return "web"
    if name.startswith(("mcp__", "mcp_")):
        return "mcp"
    return "other"


def _file_paths(payload: dict[str, Any], tool_input: dict[str, Any]) -> list[str]:
    for key in ("file_path", "path", "target_file", "notebook_path"):
        val = tool_input.get(key) or payload.get(key)
        if isinstance(val, str) and val:
            return [val]
    return []


class CursorAdapter:
    name = "cursor"
    label = "Cursor"

    def config_paths(self, repo: Path) -> list[Path]:
        return [repo / ".cursor" / "hooks.json"]

    def detect(self, repo: Path) -> bool:
        return (repo / ".cursor").is_dir() or bool(shutil.which("cursor") or shutil.which("cursor-agent"))

    def is_installed(self, repo: Path) -> bool:
        path = self.config_paths(repo)[0]
        if not path.is_file():
            return False
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return False
        return "covenant" in text and "cursor" in text

    def decode(self, payload: dict[str, Any]) -> NormalizedEvent | None:
        event = str(payload.get("hook_event_name") or payload.get("event") or "")
        agent = _agent_field(payload)
        session_id = payload.get("conversation_id") or payload.get("session_id")
        transcript = payload.get("transcript_path")
        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else None

        if event == "sessionStart":
            return NormalizedEvent(kind="session_start", session_id=session_id, source="startup", agent=agent)
        if event == "beforeShellExecution":
            cmd = str(payload.get("command") or "")
            return NormalizedEvent(
                kind="pre_tool", tool_kind="shell", tool_name="Shell", command=cmd,
                tool_input={"command": cmd}, transcript_path=transcript, usage=usage, agent=agent,
            )
        if event == "afterShellExecution":
            cmd = str(payload.get("command") or "")
            exit_code = payload.get("exit_code")
            succeeded = exit_code in (None, 0) and not payload.get("error")
            return NormalizedEvent(
                kind="post_tool", tool_kind="shell", tool_name="Shell", command=cmd,
                tool_input={"command": cmd}, succeeded=succeeded, transcript_path=transcript, usage=usage, agent=agent,
            )
        if event == "afterFileEdit":
            paths = _file_paths(payload, payload)
            return NormalizedEvent(
                kind="post_tool", tool_kind="file_write", tool_name="Edit", file_paths=paths,
                tool_input=payload, succeeded=True, transcript_path=transcript, usage=usage, agent=agent,
            )
        if event == "beforeMCPExecution":
            tool_name = str(payload.get("tool_name") or "mcp__tool")
            if not tool_name.startswith("mcp__"):
                tool_name = f"mcp__{tool_name}"
            tool_input = as_dict(payload.get("tool_input"))
            return NormalizedEvent(
                kind="pre_tool", tool_kind="mcp", tool_name=tool_name, tool_input=tool_input,
                transcript_path=transcript, usage=usage, agent=agent,
            )
        if event == "preToolUse":
            tool_name = str(payload.get("tool_name") or "")
            tool_input = as_dict(payload.get("tool_input"))
            kind = _classify_tool(tool_name)
            return NormalizedEvent(
                kind="pre_tool", tool_kind=kind, tool_name=tool_name,
                command=str(tool_input.get("command") or ""),
                file_paths=_file_paths(payload, tool_input),
                tool_input=tool_input, transcript_path=transcript, usage=usage, agent=agent,
                is_full_rewrite=tool_name in ("Write", "write_file"),
            )
        if event in ("postToolUse", "postToolUseFailure"):
            tool_name = str(payload.get("tool_name") or "")
            tool_input = as_dict(payload.get("tool_input"))
            kind = _classify_tool(tool_name)
            return NormalizedEvent(
                kind="post_tool", tool_kind=kind, tool_name=tool_name,
                command=str(tool_input.get("command") or ""),
                file_paths=_file_paths(payload, tool_input),
                tool_input=tool_input, succeeded=(event == "postToolUse"),
                transcript_path=transcript, usage=usage, agent=agent,
            )
        if event == "stop":
            return NormalizedEvent(kind="stop", session_id=session_id, agent=agent)
        return None

    def encode(self, outcome: HookOutcome, raw_payload: dict[str, Any]) -> tuple[dict[str, Any], int]:
        if outcome.event_kind == "session_start":
            out: dict[str, Any] = {}
            if outcome.additional_context:
                out["additional_context"] = outcome.additional_context
            if outcome.system_message:
                out["user_message"] = outcome.system_message
            return out, 0
        if outcome.event_kind == "pre_tool":
            if not outcome.allow:
                reason = (outcome.block_reason or "Blocked by Covenant.")[:MAX_REASON]
                return {"permission": "deny", "user_message": reason, "agent_message": reason}, 0
            return {"permission": "allow"}, 0
        if outcome.event_kind == "post_tool":
            if not outcome.allow and outcome.block_reason:
                return {"additional_context": outcome.block_reason[:MAX_REASON]}, 0
            if outcome.additional_context:
                return {"additional_context": outcome.additional_context[:MAX_REASON]}, 0
            return {}, 0
        if outcome.event_kind == "stop":
            if not outcome.allow and outcome.block_reason:
                return {"followup_message": outcome.block_reason[:MAX_REASON]}, 0
            if outcome.system_message:
                return {"user_message": outcome.system_message[:MAX_REASON]}, 0
            return {}, 0
        return {}, 0

    def fail_closed_response(self, event_name: str, message: str) -> tuple[dict[str, Any], int]:
        if event_name in ("beforeShellExecution", "preToolUse", "beforeMCPExecution"):
            reason = f"{message} Failing closed; ask the human to check Covenant."
            return {"permission": "deny", "user_message": reason, "agent_message": reason}, 2
        return {"user_message": message}, 0

    def install(self, repo: Path, state_dir: Path | None = None, *, local: bool = True, fast: bool = True) -> Path:
        from .harnesses import shell_command

        path = self.config_paths(repo)[0]
        data: dict[str, Any] = {}
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8") or "{}")
        data.setdefault("version", 1)
        hooks = data.setdefault("hooks", {})
        cmd = shell_command("cursor", repo, state_dir, fast=fast)

        plan = [
            ("sessionStart", False),
            ("beforeShellExecution", True),
            ("afterShellExecution", False),
            ("preToolUse", True),
            ("postToolUse", False),
            ("postToolUseFailure", False),
            ("afterFileEdit", False),
            ("beforeMCPExecution", True),
            ("stop", False),
        ]
        for event, fail_closed in plan:
            existing = [e for e in hooks.get(event, []) if not _is_ours(e)]
            entry: dict[str, Any] = {"command": cmd, "timeout": 300}
            if fail_closed:
                entry["failClosed"] = True
            existing.append(entry)
            hooks[event] = existing
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    def uninstall(self, repo: Path) -> list[Path]:
        path = self.config_paths(repo)[0]
        if not path.is_file():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8") or "{}")
        except (OSError, ValueError):
            return []
        if not isinstance(data, dict) or not isinstance(data.get("hooks"), dict):
            return []
        hooks = data["hooks"]
        changed = False
        for event in list(hooks):
            entries = hooks[event]
            if not isinstance(entries, list):
                continue
            kept = [e for e in entries if not (isinstance(e, dict) and _is_ours(e))]
            if len(kept) != len(entries):
                changed = True
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
        if not changed:
            return []
        if not hooks:
            del data["hooks"]
        if set(data) <= {"version"}:
            path.unlink(missing_ok=True)
        else:
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return [path]


def _is_ours(entry: dict[str, Any]) -> bool:
    text = str(entry.get("command", ""))
    return "covenant" in text and ("--harness cursor" in text or "agent-hook cursor" in text)
