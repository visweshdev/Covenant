"""GitHub Copilot / VS Code Agent Hooks adapter (`.github/hooks/covenant.json`).

Repository hooks live in `.github/hooks/*.json` (`version: 1`). Using a dedicated
`.github/hooks/covenant.json` leaves any other repository hook files untouched.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .hook_engine import MAX_REASON, HookOutcome, NormalizedEvent, ToolKind, as_dict

_SHELL_TOOLS = {"run_in_terminal", "terminal", "bash", "Bash", "powershell", "PowerShell", "shell"}
_FILE_TOOLS = {
    "create_file",
    "edit_file",
    "write_file",
    "replace_string_in_file",
    "multi_replace_string_in_file",
    "insert_edit_into_file",
    "Write",
    "Edit",
}
_WEB_TOOLS = {"fetch_webpage", "web_fetch", "web_search", "WebFetch", "WebSearch"}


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


def _decode_tool_input(raw_input: Any) -> dict[str, Any]:
    if isinstance(raw_input, dict):
        return raw_input
    if isinstance(raw_input, str) and raw_input.strip():
        try:
            parsed = json.loads(raw_input)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _file_paths(tool_input: dict[str, Any]) -> list[str]:
    paths: list[str] = []
    for key in ("filePath", "file_path", "path", "targetFile", "target_file"):
        val = tool_input.get(key)
        if isinstance(val, str) and val and val not in paths:
            paths.append(val)
    replacements = tool_input.get("replacements")
    if isinstance(replacements, list):
        for item in replacements:
            if isinstance(item, dict):
                val = item.get("filePath") or item.get("file_path")
                if isinstance(val, str) and val and val not in paths:
                    paths.append(val)
    return paths


class CopilotAdapter:
    name = "copilot"
    label = "GitHub Copilot / VS Code"

    def config_paths(self, repo: Path) -> list[Path]:
        return [repo / ".github" / "hooks" / "covenant.json"]

    def detect(self, repo: Path) -> bool:
        return (
            (repo / ".github" / "hooks").is_dir()
            or (repo / ".github" / "copilot-instructions.md").is_file()
            or (repo / ".vscode").is_dir()
        )

    def is_installed(self, repo: Path) -> bool:
        path = self.config_paths(repo)[0]
        if not path.is_file():
            return False
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return False
        return "covenant" in text and "copilot" in text

    def decode(self, payload: dict[str, Any]) -> NormalizedEvent | None:
        raw_event = str(payload.get("hook_event_name") or payload.get("event") or "")
        event = raw_event[:1].lower() + raw_event[1:] if raw_event else ""
        agent = _agent_field(payload)
        session_id = payload.get("session_id") or payload.get("sessionId")
        transcript = payload.get("transcript_path")
        usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else None

        if event == "sessionStart":
            return NormalizedEvent(
                kind="session_start", session_id=session_id,
                source=str(payload.get("source") or "startup"), agent=agent,
            )
        if event == "preToolUse":
            tool_name = str(payload.get("tool_name") or payload.get("toolName") or "")
            raw_input = payload.get("tool_input") if "tool_input" in payload else payload.get("toolArgs")
            tool_input = _decode_tool_input(raw_input)
            kind = _classify_tool(tool_name)
            return NormalizedEvent(
                kind="pre_tool", tool_kind=kind, tool_name=tool_name,
                command=str(tool_input.get("command") or tool_input.get("cmd") or ""),
                file_paths=_file_paths(tool_input),
                tool_input=tool_input, transcript_path=transcript, usage=usage, agent=agent,
                is_full_rewrite=tool_name in ("create_file", "write_file", "Write"),
            )
        if event in ("postToolUse", "postToolUseFailure"):
            tool_name = str(payload.get("tool_name") or payload.get("toolName") or "")
            raw_input = payload.get("tool_input") if "tool_input" in payload else payload.get("toolArgs")
            tool_input = _decode_tool_input(raw_input)
            tool_result = as_dict(payload.get("tool_result"))
            exit_code = tool_result.get("exit_code")
            succeeded = (event == "postToolUse") and exit_code in (None, 0) and not tool_result.get("error")
            kind = _classify_tool(tool_name)
            return NormalizedEvent(
                kind="post_tool", tool_kind=kind, tool_name=tool_name,
                command=str(tool_input.get("command") or tool_input.get("cmd") or ""),
                file_paths=_file_paths(tool_input),
                tool_input=tool_input, succeeded=succeeded,
                transcript_path=transcript, usage=usage, agent=agent,
            )
        if event in ("stop", "agentStop"):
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
                reason = (outcome.block_reason or "Blocked by Covenant.")[:MAX_REASON]
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PreToolUse",
                        "permissionDecision": "deny",
                        "permissionDecisionReason": reason,
                    }
                }, 0
            return {}, 0
        if outcome.event_kind == "post_tool":
            if not outcome.allow and outcome.block_reason:
                return {"decision": "block", "reason": outcome.block_reason[:MAX_REASON]}, 0
            if outcome.additional_context:
                return {
                    "hookSpecificOutput": {
                        "hookEventName": "PostToolUse",
                        "additionalContext": outcome.additional_context[:MAX_REASON],
                    }
                }, 0
            return {}, 0
        if outcome.event_kind == "stop":
            if not outcome.allow and outcome.block_reason:
                return {"decision": "block", "reason": outcome.block_reason[:MAX_REASON]}, 0
            if outcome.system_message:
                return {"systemMessage": outcome.system_message[:MAX_REASON]}, 0
            return {}, 0
        return {}, 0

    def fail_closed_response(self, event_name: str, message: str) -> tuple[dict[str, Any], int]:
        if event_name.lower() == "pretooluse":
            reason = f"{message} Failing closed; ask the human to check Covenant."
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                }
            }, 2
        return {"systemMessage": message}, 0

    def install(self, repo: Path, state_dir: Path | None = None, *, local: bool = True, fast: bool = True) -> Path:
        from .harnesses import shell_command

        path = self.config_paths(repo)[0]
        cmd = shell_command("copilot", repo, state_dir, fast=fast)
        entry = {"type": "command", "command": cmd, "timeout": 300}
        data = {
            "version": 1,
            "hooks": {
                "sessionStart": [entry],
                "preToolUse": [entry],
                "postToolUse": [entry],
                "stop": [entry],
            },
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        return path

    def uninstall(self, repo: Path) -> list[Path]:
        path = self.config_paths(repo)[0]
        if not self.is_installed(repo):
            return []
        path.unlink(missing_ok=True)
        return [path]
