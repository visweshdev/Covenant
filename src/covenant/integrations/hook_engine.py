"""Shared hook engine: harness-agnostic enforcement for coding agent lifecycle events.

Each agent harness (Claude Code, Cursor, Gemini CLI, Codex CLI, GitHub Copilot) translates
its wire JSON into a `NormalizedEvent`, calls `HookEngine.handle()`, and encodes the
resulting `HookOutcome` back into the harness's stdout JSON and exit code.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from .. import snapshots, testcmd
from ..events import Commit, Edit, Effect, Push, Run, TestRun
from ..feedback import ViolationReport
from ..monitors.effects import normalize_path
from ..paths import control_paths, is_under
from ..runtime import Decision, Runtime
from ..verifiers.command_guard import expand_shell_command

MAX_REASON = 9000

EventKind = Literal["session_start", "pre_tool", "post_tool", "stop"]
ToolKind = Literal["shell", "file_write", "web", "mcp", "other"]

# `git [global options] commit|push`, anywhere in a compound command.
_GIT_ACTION = re.compile(
    r"(?:^|[;&|(`\s])git(?:\s+(?:-[cC]\s+\S+|--git-dir(?:=|\s+)\S+|--work-tree(?:=|\s+)\S+|--?[\w-]+(?:=\S+)?))*\s+(commit|push)\b"
)
_BYPASS = re.compile(
    r"--no-verify|core\.hooksPath|disableAllHooks|"
    r"\bgit\b[^;&|]*\bcommit\b[^;&|]*\s-[a-zA-Z]*n[a-zA-Z]*\b"
)
_HOOK_API_SPOOF = re.compile(
    r"\bCOVENANT_HOOK_TOKEN\b|\bserver-token\b|\bdaemon\.json\b|"
    r"https?://(?:hooks|127\.0\.0\.1|localhost)(?::\d+)?/(?:hook(?:/\w+)?|git/pre-(?:commit|push)|shutdown)\b",
    re.IGNORECASE,
)
_WRITES = re.compile(
    r"(>|\brm\b|\bmv\b|\bcp\b|\bsed\s+-i|\btee\b|\bchmod\b|\btruncate\b|\bdel\b|\bln\b|\bdd\b|"
    r"Remove-Item|Set-Content|Out-File|Move-Item|Copy-Item|\bunlink\b|\.write_text|\.write_bytes|"
    r"\.unlink|os\.remove|shutil\.(?:rmtree|move)|open\([^)]*['\"][wa])"
)
_DELETES = re.compile(r"\b(?:rm|del|unlink|Remove-Item)\b|os\.remove|shutil\.rmtree|\.unlink", re.IGNORECASE)
_TRUNCATES = re.compile(r"\btruncate\b|(?<!>)>\s*[^\s>&]", re.IGNORECASE)
_REDIRECT_TARGET = re.compile(r"(?:^|[^0-9&])>>?\s*(['\"]?)([^\s;&|'\"]+)\1")
_SINGLE_QUOTED = re.compile(r"'([^'\n]+)'")
_DOUBLE_QUOTED = re.compile(r'"([^"\n]+)"')
_PATCH_PATH = re.compile(r"^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s*(.+?)\s*$|^\*\*\*\s+Move\s+to:\s*(.+?)\s*$", re.MULTILINE)


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def is_test_run(command: str, test_cmds: list[str]) -> str | None:
    """The test command this shell call runs, if it runs the whole suite and its exit status
    reflects the tests (see `testcmd`)."""
    return testcmd.match(command, test_cmds).cmd


def git_actions(command: str) -> list[str]:
    return [m.group(1) for m in _GIT_ACTION.finditer(command)]


def parse_patch_paths(patch_text: str) -> list[str]:
    """Extract target file paths from a Codex/unified `apply_patch` payload."""
    paths: list[str] = []
    for match in _PATCH_PATH.finditer(patch_text or ""):
        raw = (match.group(1) or match.group(2) or "").strip()
        if raw and raw not in paths:
            paths.append(raw)
    return paths


@dataclass
class NormalizedEvent:
    kind: EventKind
    session_id: str | None = None
    source: str = "startup"
    tool_kind: ToolKind = "other"
    tool_name: str = ""
    command: str = ""
    file_paths: list[str] = field(default_factory=list)
    tool_input: dict[str, Any] = field(default_factory=dict)
    succeeded: bool = True
    transcript_path: str | None = None
    usage: dict[str, Any] | None = None
    agent: str | None = None
    is_full_rewrite: bool = False


@dataclass
class HookOutcome:
    event_kind: EventKind
    allow: bool = True
    block_reason: str | None = None
    additional_context: str | None = None
    system_message: str | None = None
    escalated: bool = False


class HookEngine:
    """Harness-independent policy evaluation for agent lifecycle hooks."""

    def __init__(self, runtime: Runtime):
        self.rt = runtime
        self.controls = control_paths(runtime.repo_root, runtime.covenant_path, runtime.state_dir)
        self.controls += [Path(p) for p in runtime.session.get("policy_files", [])]

    def handle(self, event: NormalizedEvent) -> HookOutcome:
        if event.agent is not None:
            self.rt.agent = event.agent
        if event.kind == "session_start":
            return self.session_start(event)
        if event.kind == "pre_tool":
            return self.pre_tool(event)
        if event.kind == "post_tool":
            return self.post_tool(event)
        if event.kind == "stop":
            return self.stop(event)
        return HookOutcome(event_kind=event.kind)

    def session_start(self, event: NormalizedEvent) -> HookOutcome:
        notes: list[str] = []
        current_id = self.rt.session.get("agent_session_id") or self.rt.session.get("claude_session_id")
        fresh = event.source in ("startup", "clear") and current_id != event.session_id
        session_meta = {"agent_session_id": event.session_id, "claude_session_id": event.session_id}
        if not self.rt.has_session or fresh:
            if self.rt.repo_covenant_changed():
                notes.append(
                    "covenant.yaml changed since it was last approved, so the previously approved version stays "
                    "in force. Run `covenant start` to approve the new one."
                )
                self.rt.update_session(**session_meta)
            else:
                self.rt.start(session_meta)
        rules = len(self.rt.covenant.enforced())
        unenforced = [c for c in self.rt.covenant.clauses if c.status.value == "unenforceable"]
        if unenforced:
            noun = "1 rule is" if len(unenforced) == 1 else f"{len(unenforced)} rules are"
            notes.append(f"WARNING: {noun} NOT enforced ({', '.join(c.id for c in unenforced)}).")
        return HookOutcome(
            event_kind="session_start",
            allow=True,
            additional_context=self.rules_summary(),
            system_message=" ".join([f"Covenant: {rules} rules enforced."] + notes),
        )

    def pre_tool(self, event: NormalizedEvent) -> HookOutcome:
        # Any protected file already modified before this tool runs was edited outside the agent
        # (e.g. by the human); adopt it as the new baseline so a later rollback never destroys it.
        self.rt.adopt_external_changes()
        if event.tool_kind == "file_write":
            for path in event.file_paths:
                if path and is_under(path, self.controls):
                    return HookOutcome(
                        event_kind="pre_tool",
                        allow=False,
                        block_reason=f"Covenant: {path} belongs to Covenant's own setup and can't be changed by the agent.",
                    )
        if event.tool_kind in ("file_write", "shell", "web", "mcp"):
            reports = self.rt.budget_reports(event.transcript_path, count=False, payload_usage=event.usage)
            if reports:
                return self._refuse("Covenant: this task's budget is used up", reports)
        denied = self._pre_tool_checks(event)
        if denied is not None:
            return denied
        if event.tool_kind in ("file_write", "shell", "web", "mcp"):
            self.rt.budget_reports(event.transcript_path, count=True, payload_usage=event.usage)
        self._snapshot_if_risky(event)
        return HookOutcome(event_kind="pre_tool", allow=True)

    def _snapshot_if_risky(self, event: NormalizedEvent) -> None:
        if not self.rt.has_session:
            return
        label = None
        if event.tool_kind == "shell" and snapshots.RISKY.search(event.command):
            label = f"before: {event.command[:150]}"
        elif event.tool_kind == "file_write" and event.is_full_rewrite and event.file_paths:
            first = event.file_paths[0]
            if Path(first).is_file():
                label = f"before rewriting {normalize_path(first, self.rt.repo_root)}"
        if label:
            snapshots.maybe_take(self.rt.repo_root, self.rt.state_dir, label)

    def _pre_tool_checks(self, event: NormalizedEvent) -> HookOutcome | None:
        if event.tool_kind in ("web", "mcp"):
            reports = self.rt.tool_reports(event.tool_name, event.tool_input)
            return self._refuse("Covenant refused this tool call", reports) if reports else None
        if event.tool_kind == "file_write":
            for path in event.file_paths:
                if not path:
                    continue
                target = Path(path) if Path(path).is_absolute() else self.rt.repo_root / path
                op = "overwrite" if target.exists() else "write"
                reports = self.rt.would_violate(Effect(op=op, target=path))
                if reports:
                    return self._refuse("Covenant denied this edit", reports)
                reports = self.rt.scope_reports(path)
                if reports:
                    return self._refuse("Covenant denied this edit", reports)
            return None
        if event.tool_kind == "shell":
            command = event.command
            expanded = expand_shell_command(command)
            if _BYPASS.search(command) or _BYPASS.search(expanded):
                return HookOutcome(
                    event_kind="pre_tool",
                    allow=False,
                    block_reason="Covenant: commands that skip or redirect git hooks or disable hooks are not allowed.",
                )
            if _HOOK_API_SPOOF.search(command) or _HOOK_API_SPOOF.search(expanded):
                return HookOutcome(
                    event_kind="pre_tool",
                    allow=False,
                    block_reason="Covenant: reading hook tokens or calling the Covenant hook server directly is not allowed.",
                )
            if (_WRITES.search(command) or _WRITES.search(expanded)) and (
                self._mentions_control_path(command) or self._mentions_control_path(expanded)
            ):
                return HookOutcome(
                    event_kind="pre_tool",
                    allow=False,
                    block_reason="Covenant: this command would modify Covenant's own files, which only a human can change.",
                )
            reports = self.rt.command_reports(command)
            if reports:
                return self._refuse("Covenant refused this command", reports)
            if _WRITES.search(command) or _WRITES.search(expanded):
                protected_reports = self._shell_write_reports(expanded)
                if protected_reports:
                    return self._refuse("Covenant denied this command", protected_reports)
            actions = list(dict.fromkeys(git_actions(command) + git_actions(expanded)))
            for action in actions:
                decision = self.rt.record(Commit() if action == "commit" else Push(), dry_run=True)
                if not decision.allowed:
                    return HookOutcome(
                        event_kind="pre_tool",
                        allow=False,
                        block_reason=self.render(f"Covenant blocked git {action}", decision.blocking),
                    )
        return None

    def _shell_write_reports(self, command: str) -> list[ViolationReport]:
        """Check file/directory targets of mutating shell commands against protected paths and scope rules."""
        candidates: list[str] = []
        for _, target in _REDIRECT_TARGET.findall(command):
            if target and target != "/dev/null" and not target.startswith("&"):
                candidates.append(target)
        for quoted in _SINGLE_QUOTED.findall(command) + _DOUBLE_QUOTED.findall(command):
            if "/" in quoted or "\\" in quoted or (self.rt.repo_root / quoted).exists():
                candidates.append(quoted)
        try:
            tokens = shlex.split(command, posix=True)
        except ValueError:
            tokens = command.split()
        for tok in tokens:
            cleaned = tok.strip(";,|&()<>'\"")
            if not cleaned or cleaned.startswith("-") or cleaned in ("/dev/null", ".", ".."):
                continue
            if "/" in cleaned or "\\" in cleaned or (self.rt.repo_root / cleaned).exists():
                candidates.append(cleaned)

        default_op = "delete" if _DELETES.search(command) else ("truncate" if _TRUNCATES.search(command) else "overwrite")
        seen: set[str] = set()
        for raw in candidates:
            rel = normalize_path(raw, self.rt.repo_root)
            if not rel or rel in seen or rel.startswith(("~", "/")) or re.match(r"^[A-Za-z]:", rel):
                continue
            seen.add(rel)
            full = self.rt.repo_root / rel
            targets_to_check: list[tuple[str, str]] = []
            if full.is_dir():
                targets_to_check.append((default_op, f"{rel.rstrip('/')}/__dir__"))
                for child in list(full.rglob("*"))[:5]:
                    if child.is_file():
                        targets_to_check.append((default_op, normalize_path(str(child), self.rt.repo_root)))
            else:
                op = default_op if (full.exists() or default_op == "delete") else "write"
                targets_to_check.append((op, rel))
            for op, target in targets_to_check:
                reports = self.rt.would_violate(Effect(op=op, target=target))
                if reports:
                    return reports
            if not full.is_dir():
                scope_reps = self.rt.scope_reports(rel)
                if scope_reps:
                    return scope_reps
        return []

    def post_tool(self, event: NormalizedEvent) -> HookOutcome:
        if event.tool_kind == "file_write":
            if not event.succeeded:
                return HookOutcome(event_kind="post_tool", allow=True)
            paths = event.file_paths or [""]
            all_reports: list[ViolationReport] = []
            for path in paths:
                decision = self.rt.record(Edit(path=normalize_path(path, self.rt.repo_root)))
                all_reports.extend(decision.reports)
            if all_reports:
                return HookOutcome(
                    event_kind="post_tool",
                    allow=False,
                    block_reason=self.render("Covenant found a problem after this step", all_reports),
                )
            return HookOutcome(event_kind="post_tool", allow=True)
        if event.tool_kind == "shell":
            command = event.command
            exit_code = 0 if event.succeeded else 1
            found = testcmd.match(command, self.rt.test_commands)
            rt_event = TestRun(cmd=found.cmd, exit_code=exit_code) if found.cmd else Run(cmd=command, exit_code=exit_code)
            decision = self.rt.record(rt_event)
            if event.succeeded and "commit" in git_actions(command):
                warnings = self.rt.advisory_reports()
                if warnings:
                    note = self.render(
                        "Covenant's review found possible problems with rules it can't check "
                        "automatically (advisory; fix them in a follow-up commit if you agree)",
                        warnings,
                    )
                    return HookOutcome(event_kind="post_tool", allow=True, additional_context=note)
            if found.why_not and event.succeeded:
                note = f"Covenant: this test run doesn't count toward running the tests, because {found.why_not}."
                if decision.reports:
                    reason = note + "\n" + self.render("Covenant found a problem after this step", decision.reports)
                    return HookOutcome(event_kind="post_tool", allow=False, block_reason=reason)
                return HookOutcome(event_kind="post_tool", allow=True, additional_context=note)
            return self._feedback(decision)
        return HookOutcome(event_kind="post_tool", allow=True)

    def stop(self, event: NormalizedEvent) -> HookOutcome:
        decision = self.rt.check("task-end")
        blocking = decision.blocking
        if not blocking:
            warnings = [r for r in decision.reports if r.on_violation.value == "warn"]
            if warnings:
                return HookOutcome(
                    event_kind="stop",
                    allow=True,
                    system_message=self.render("Covenant review notes (advisory)", warnings),
                )
            return HookOutcome(event_kind="stop", allow=True)
        if any(r.escalated or r.on_violation.value == "ask_human" for r in blocking):
            return HookOutcome(
                event_kind="stop",
                allow=True,
                escalated=True,
                system_message=self.render("Covenant: these violations need a human before this task is done", blocking),
            )
        return HookOutcome(
            event_kind="stop",
            allow=False,
            block_reason=self.render("Covenant: the task can't end while rules are broken", blocking),
        )

    def _feedback(self, decision: Decision) -> HookOutcome:
        if not decision.reports:
            return HookOutcome(event_kind="post_tool", allow=True)
        return HookOutcome(
            event_kind="post_tool",
            allow=False,
            block_reason=self.render("Covenant found a problem after this step", decision.reports),
        )

    def _mentions_control_path(self, command: str) -> bool:
        lowered = command.replace("\\", "/").lower()
        needles = {
            "covenant.yaml",
            ".git/hooks",
            ".git/config",
            ".claude/settings",
            ".cursor/hooks.json",
            ".gemini/settings.json",
            ".codex/hooks.json",
            ".github/hooks",
            ".covenant",
        }
        needles |= {str(p).replace("\\", "/").lower() for p in self.controls}
        needles.add(self.rt.covenant_path.name.lower())
        return any(n in lowered for n in needles)

    def rules_summary(self) -> str:
        lines = ["This repository is governed by Covenant. These rules are enforced by real checks, not by trust:"]
        for c in self.rt.covenant.enforced():
            lines.append(f"- {c.id}: {c.source_span}")
        for c in self.rt.covenant.clauses:
            if c not in self.rt.covenant.enforced():
                lines.append(f"- {c.id} (not automatically checked; follow it anyway): {c.source_span}")
        if self.rt.test_commands:
            cmds = " or ".join(f"`{c}`" for c in self.rt.test_commands)
            lines.append(f"Run tests with exactly {cmds}, on its own (no pipes or `||`), so Covenant records the result.")
        lines.append("If Covenant blocks something, read its report: it names the rule, the evidence and how to fix it.")
        return "\n".join(lines)

    def _refuse(self, header: str, reports: list[ViolationReport]) -> HookOutcome:
        self.rt.log_refusal(header, reports)
        return HookOutcome(event_kind="pre_tool", allow=False, block_reason=self.render(header, reports))

    @staticmethod
    def render(header: str, reports: list[ViolationReport]) -> str:
        lines = [header + ":"]
        for r in reports:
            hint = f" Fix: {r.repair_hints[0]}" if r.repair_hints else ""
            esc = " (repeated; ask the human)" if r.escalated else ""
            lines.append(f"- {r.violation} ({r.clause}){esc}.{hint}")
        details = json.dumps([r.model_dump(mode="json", exclude_defaults=True) for r in reports], indent=1)
        text = "\n".join(lines) + "\nDetails:\n" + details
        return text if len(text) <= MAX_REASON else text[: MAX_REASON - 20] + "\n...(truncated)"
