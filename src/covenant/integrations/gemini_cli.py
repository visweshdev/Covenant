"""Gemini CLI native hooks adapter (`.gemini/settings.json`).

Gemini CLI configures hooks in `.gemini/settings.json` with millisecond timeouts and
events `SessionStart`, `BeforeTool`, `AfterTool`, and `AfterAgent`.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .hook_engine import MAX_REASON, HookOutcome, NormalizedEvent, ToolKind, as_dict

_SHELL_TOOLS = {"run_shell_command", "shell", "bash"}
_FILE_TOOLS = {"write_file", "replace", "edit_file"}
_WEB_TOOLS = {"web_fetch", "google_web_search"}
_TOOL_MATCHER = "run_shell_command|write_file|replace|edit_file|web_fetch|google_web_search|mcp_.*"


def _agent_field(payload: dict[str, Any]) -> str | None:
    return str(payload.get("covenant_agent") or "") if "covenant_agent" in payload else None


def _classify_tool(name: str) -> ToolKind:
    if name in _SHELL_TOOLS:
        return "shell"
    if name in _FILE_TOOLS:
        return "file_write"
    if name in _WEB_TOOLS:
        return "web"
    if name.startswith(("mcp_", "mcp__")):
        return "mcp"
    return "other"


def _file_paths(tool_input: dict[str, Any]) -> list[str]:
    for key in ("file_path", "path", "target_file"):
        val = tool_input.get(key)
        if isinstance(val, str) and val:
            return [val]
    return []


class GeminiCliAdapter:
    name = "gemini"
    label = "Gemini CLI"

    def config_paths(self, repo: Path) -> list[Path]:
        return [repo / ".gemini" / "settings.json"]

    def detect(self, repo: Path) -> bool:
        return (repo / ".gemini").is_dir() or bool(shutil.which("gemini"))

    def is_installed(self, repo: Path) -> bool:
        path = self.config_paths(repo)[0]
        if not path.is_file():
            return False
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return False
        return "covenant" in text and "gemini" in text

    def decode(self, payload: dict[str, Any]) -> NormalizedEvent | None:
        event = str(payload.get("hook_event_name") or "")
        agent = _agent_field(payload)
        session_id = payload.get("session_id")
        transcript = payload.get("transcript_path")
        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else None

        if event == "SessionStart":
            return NormalizedEvent(
                kind="session_start", session_id=session_id,
                source=str(payload.get("source") or "startup"), agent=agent,
            )
        if event == "BeforeTool":
            tool_name = str(payload.get("tool_name") or "")
            tool_input = as_dict(payload.get("tool_input"))
            kind = _classify_tool(tool_name)
            return NormalizedEvent(
                kind="pre_tool", tool_kind=kind, tool_name=tool_name,
                command=str(tool_input.get("command") or ""),
                file_paths=_file_paths(tool_input),
                tool_input=tool_input, transcript_path=transcript, usage=usage, agent=agent,
                is_full_rewrite=(tool_name == "write_file"),
            )
        if event == "AfterTool":
            tool_name = str(payload.get("tool_name") or "")
            tool_input = as_dict(payload.get("tool_input"))
            tool_response = as_dict(payload.get("tool_response"))
            exit_code = tool_response.get("exit_code")
            succeeded = not bool(tool_response.get("error")) and exit_code in (None, 0)
            kind = _classify_tool(tool_name)
            return NormalizedEvent(
                kind="post_tool", tool_kind=kind, tool_name=tool_name,
                command=str(tool_input.get("command") or ""),
                file_paths=_file_paths(tool_input),
                tool_input=tool_input, succeeded=succeeded,
                transcript_path=transcript, usage=usage, agent=agent,
            )
        if event == "AfterAgent":
            return NormalizedEvent(kind="stop", session_id=session_id, agent=agent)
        return None

    def encode(self, outcome: HookOutcome, raw_payload: dict[str, Any]) -> tuple[dict[str, Any], int]:
        if outcome.event_kind == "session_start":
            out: dict[str, Any] = {}
            if outcome.additional_context:
                out["hookSpecificOutput"] = {
                    "hookEventName": "SessionStart",
                    "additionalContext": outcome.additional_context,
                }
            if outcome.system_message:
                out["systemMessage"] = outcome.system_message
            return out, 0
        if outcome.event_kind == "pre_tool":
            if not outcome.allow:
                return {"decision": "deny", "reason": (outcome.block_reason or "Blocked by Covenant.")[:MAX_REASON]}, 0
            return {"decision": "allow"}, 0
        if outcome.event_kind == "post_tool":
            if not outcome.allow and outcome.block_reason:
                return {"decision": "deny", "reason": outcome.block_reason[:MAX_REASON]}, 0
            if outcome.additional_context:
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "AfterTool",
                        "additionalContext": outcome.additional_context[:MAX_REASON],
                    }
                }, 0
            return {}, 0
        if outcome.event_kind == "stop":
            if not outcome.allow and outcome.block_reason:
                return {"decision": "deny", "reason": outcome.block_reason[:MAX_REASON]}, 0
            if outcome.system_message:
                return {"systemMessage": outcome.system_message[:MAX_REASON]}, 0
            return {}, 0
        return {}, 0

    def fail_closed_response(self, event_name: str, message: str) -> tuple[dict[str, Any], int]:
        if event_name == "BeforeTool":
            return {"decision": "deny", "reason": f"{message} Failing closed; ask the human to check Covenant."}, 2
        return {"systemMessage": message}, 0

    def install(self, repo: Path, state_dir: Path | None = None, *, local: bool = True, fast: bool = True) -> Path:
        from .harnesses import shell_command

        path = self.config_paths(repo)[0]
        data: dict[str, Any] = {}
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8") or "{}")
        hooks = data.setdefault("hooks", {})
        cmd = shell_command("gemini", repo, state_dir, fast=fast)

        plan = [
            ("SessionStart", "startup"),
            ("BeforeTool", _TOOL_MATCHER),
            ("AfterTool", _TOOL_MATCHER),
            ("AfterAgent", "*"),
        ]
        for event, matcher in plan:
            groups = [g for g in hooks.get(event, []) if not _is_ours(g)]
            entry: dict[str, Any] = {
                "name": f"covenant-{event.lower()}",
                "type": "command",
                "command": cmd,
                "timeout": 300_000,  # Gemini CLI timeouts are in milliseconds
            }
            group: dict[str, Any] = {"matcher": matcher, "hooks": [entry]}
            groups.append(group)
            hooks[event] = groups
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
            groups = hooks[event]
            if not isinstance(groups, list):
                continue
            kept = [g for g in groups if not (isinstance(g, dict) and _is_ours(g))]
            if len(kept) != len(groups):
                changed = True
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
        if not changed:
            return []
        if not hooks:
            del data["hooks"]
        if data:
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        else:
            path.unlink(missing_ok=True)
        return [path]


def _is_ours(group: dict[str, Any]) -> bool:
    return any(
        "covenant" in str(h.get("command", ""))
        and ("--harness gemini" in str(h.get("command", "")) or "agent-hook gemini" in str(h.get("command", "")))
        for h in group.get("hooks", [])
    )
