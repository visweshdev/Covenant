"""The runtime: judges every event against the approved Covenant. No LLM is involved.

State lives in `state_dir` (outside the repo by default, see paths.py) so separate
processes (Claude Code hooks, git hooks, the CLI) share one trace:

    session.json            start time, pinned baselines, hashes of Covenant's own files
    covenant.approved.yaml  the Covenant as approved at start; edits to the repo copy don't count
    trace.jsonl             every event that happened, replayed on load
    reports.jsonl           every decision that raised a violation, for audit
    snapshot/               copies of protected files, for rollback
    lock                    serializes concurrent hooks
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import alerts, policy
from .events import EVENT_ADAPTER, GATED_EVENTS, Commit, Effect, Event, Push, TestRun
from .feedback import ViolationReport
from .ir import Clause, ClauseKind, Covenant, OnViolation
from .locking import file_lock
from .monitors.effects import EffectMonitor, normalize_path
from .monitors.snapshot import CopySnapshotter
from .monitors.trace import ATOMS, TraceMonitor
from .paths import claude_settings_files, default_state_dir, harness_config_files
from .verifiers import (
    api_surface,
    budget,
    command_guard,
    dependency_diff,
    diff_guard,
    llm_review,
    ownership,
    schema_guard,
    source_api,
    sqlite_guard,
    ts_api_surface,
)
from .verifiers.test_gate import run_tests

SemanticVerifier = Callable[[Clause, Path, "str | None"], list[ViolationReport]]
SEMANTIC_VERIFIERS: dict[str, SemanticVerifier] = {
    "api_surface_diff": api_surface.verify,
    "ts_api_surface_diff": ts_api_surface.verify,
    "schema_guard": schema_guard.verify,
    "dependency_diff": dependency_diff.verify,
    "source_api_diff": source_api.verify,
    "path_owner": ownership.verify,
    **diff_guard.VERIFIERS,
}
PRE_ACTION_CHECKERS = {"command_guard", "budget"}  # judged before an action, not as file effects
MISSING = "<missing>"


@dataclass
class Decision:
    event: str
    allowed: bool
    reports: list[ViolationReport] = field(default_factory=list)

    @property
    def escalated(self) -> bool:
        return any(r.escalated or r.on_violation is OnViolation.ASK_HUMAN for r in self.reports)

    @property
    def blocking(self) -> list[ViolationReport]:
        return [r for r in self.reports if not is_resolved(r)]

    @property
    def exit_code(self) -> int:
        """0 = clean, 1 = violations (agent should revise), 2 = needs a human. Warnings alone are clean."""
        if not [r for r in self.reports if r.on_violation is not OnViolation.WARN]:
            return 0
        return 2 if self.escalated else 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "event": self.event,
            "allowed": self.allowed,
            "reports": [r.model_dump(mode="json") for r in self.reports],
        }


def is_resolved(report: ViolationReport) -> bool:
    """An effect (or lost database rows) rolled back successfully no longer needs to block anything,
    and an advisory warning never does."""
    if report.on_violation is OnViolation.WARN:
        return True
    restorable = report.kind is ClauseKind.EFFECT_PROHIBITION or report.checker == "sqlite_guard"
    return restorable and report.evidence.get("rolled_back") is True


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else MISSING


class Runtime:
    def __init__(
        self,
        covenant: Covenant,
        repo_root: str | Path,
        state_dir: str | Path | None = None,
        escalate_after: int = 5,
        covenant_path: str | Path | None = None,
    ):
        self.repo_root = Path(repo_root).resolve()
        self.state_dir = Path(state_dir).resolve() if state_dir else default_state_dir(self.repo_root)
        self.covenant_path = Path(covenant_path).resolve() if covenant_path else self.repo_root / "covenant.yaml"
        self.escalate_after = escalate_after
        self.agent: str | None = None  # who is acting (COVENANT_AGENT); None = this process's environment
        self._configure(covenant)
        with self._lock():
            self._load_state()

    @classmethod
    def open(
        cls,
        repo_root: str | Path,
        covenant_path: str | Path | None = None,
        state_dir: str | Path | None = None,
        pinned: bool = True,
        **kwargs: Any,
    ) -> Runtime | None:
        """Load the approved Covenant for a repo (or the repo's file if none is approved yet)."""
        repo = Path(repo_root).resolve()
        cov_path = Path(covenant_path).resolve() if covenant_path else repo / "covenant.yaml"
        sdir = Path(state_dir).resolve() if state_dir else default_state_dir(repo)
        approved = sdir / "covenant.approved.yaml"
        if pinned and approved.exists():
            covenant = Covenant.load(approved)
        elif cov_path.exists():
            covenant = policy.load(cov_path)[0]
        else:
            return None
        return cls(covenant, repo, sdir, covenant_path=cov_path, **kwargs)

    def _configure(self, covenant: Covenant) -> None:
        self.covenant = covenant
        effects = covenant.enforced(ClauseKind.EFFECT_PROHIBITION)
        self.effect_monitors = [EffectMonitor(c, self.repo_root) for c in effects if c.checker not in PRE_ACTION_CHECKERS]
        self.command_clauses = [c for c in effects if c.checker == "command_guard"]
        self.budget_clauses = [c for c in effects if c.checker == "budget"]
        self.semantic_clauses = covenant.enforced(ClauseKind.SEMANTIC_INVARIANT)
        self.sqlite_clauses = [c for c in self.semantic_clauses if c.checker == "sqlite_guard"]

    # state

    def _lock(self):
        return file_lock(self.state_dir / "lock")

    @property
    def has_session(self) -> bool:
        return (self.state_dir / "session.json").exists()

    @property
    def approved_path(self) -> Path:
        return self.state_dir / "covenant.approved.yaml"

    def _fresh_monitors(self) -> None:
        self.trace_monitors = [
            (c, TraceMonitor(c.params["formula"]))
            for c in self.covenant.enforced(ClauseKind.TEMPORAL_OBLIGATION)
        ]
        self.trace: list[Event] = []

    def _read_lines(self, name: str) -> list[str]:
        path = self.state_dir / name
        if not path.exists():
            return []
        return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def _load_state(self) -> None:
        self._fresh_monitors()
        self.snapshotter = CopySnapshotter(self.state_dir, self.repo_root)
        session_path = self.state_dir / "session.json"
        self.session: dict[str, Any] = (
            json.loads(session_path.read_text(encoding="utf-8")) if session_path.exists() else {}
        )
        starts = self.session.get("clause_start", {})  # rules added mid-task apply from then on
        for n, line in enumerate(self._read_lines("trace.jsonl")):
            event = EVENT_ADAPTER.validate_json(line)
            for clause, monitor in self.trace_monitors:
                if n >= starts.get(clause.id, 0):
                    monitor.step(event)
            self.trace.append(event)
        self.block_counts: Counter[str] = Counter()
        for line in self._read_lines("reports.jsonl"):
            self.block_counts.update(json.loads(line).get("counted", []))

    def _integrity_files(self) -> list[Path]:
        hooks = self.repo_root / ".git" / "hooks"
        files = [self.covenant_path, hooks / "pre-commit", hooks / "pre-push", claude_settings_files(self.repo_root)[0]]
        for cfg in harness_config_files(self.repo_root):
            if cfg.is_file() and cfg not in files:
                files.append(cfg)
        return files

    def start(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        """Begin a task: approve the Covenant file, reset the trace, snapshot data, pin baselines."""
        with self._lock():
            self.state_dir.mkdir(parents=True, exist_ok=True)
            policy_files: list[Path] = []
            if self.covenant_path.exists():
                merged, policy_files = policy.load(self.covenant_path)
                self._configure(merged)
                merged.dump(self.approved_path)  # team policies merged in; edits to the sources don't count
            self._archive_session()
            for name in ("trace.jsonl", "reports.jsonl"):
                (self.state_dir / name).unlink(missing_ok=True)
            self._fresh_monitors()
            self.block_counts = Counter()
            baselines = {}
            for clause in self.semantic_clauses:
                ref = clause.params.get("baseline")
                if ref:
                    baselines[clause.id] = self._git_rev_parse(ref)
            self.snapshotter = CopySnapshotter(self.state_dir, self.repo_root)
            files = self.snapshotter.take(self.effect_monitors)
            shutil.rmtree(self.state_dir / "sqlite", ignore_errors=True)
            databases = sum(sqlite_guard.Snapshot(self.state_dir, c).take(c, self.repo_root) for c in self.sqlite_clauses)
            try:
                start_head: str | None = self._git_rev_parse("HEAD")
            except ValueError:
                start_head = None
            self.session = {
                "started_at": datetime.now(UTC).isoformat(),
                "repo": str(self.repo_root),
                "start_head": start_head,
                "baselines": baselines,
                "snapshot_files": files,
                "snapshot_databases": databases,
                "integrity": {str(p): _file_hash(p) for p in self._integrity_files() + policy_files},
                "sources": {str(p): _file_hash(p) for p in [self.covenant_path, *policy_files]},
                "policy_files": [str(p) for p in policy_files],
                **(extra or {}),
            }
            self._write_session()
            return self.session

    def _archive_session(self, keep: int = 30) -> None:
        """Keep the finished session's record (for the dashboard's history) before starting anew."""
        session_file = self.state_dir / "session.json"
        if not session_file.is_file() or (not (self.state_dir / "trace.jsonl").exists() and not (self.state_dir / "reports.jsonl").exists()):
            return
        try:
            started = json.loads(session_file.read_text(encoding="utf-8")).get("started_at") or "unknown"
        except ValueError:
            started = "unknown"
        folder = self.state_dir / "history" / re.sub(r"[^\w.-]", "-", started)[:40]
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("session.json", "trace.jsonl", "reports.jsonl", "covenant.approved.yaml"):
            if (self.state_dir / name).is_file():
                shutil.copy2(self.state_dir / name, folder / name)
        old = sorted((self.state_dir / "history").iterdir())
        for stale in old[:-keep]:
            shutil.rmtree(stale, ignore_errors=True)

    def amend(self) -> list[str]:
        """Approve new rules mid-task. They apply from now on; the trace, snapshots and
        baselines of the rules already approved stay as they are.

        Only additions are accepted: a changed or removed rule, or any other tampering
        with Covenant's setup, needs `covenant start`, which a human runs.
        """
        with self._lock():
            self._load_state()
            if not self.session:
                raise ValueError("no task in progress; run `covenant start` instead")
            sources = set(self.session.get("sources", {}))
            other = [r for r in self._integrity_reports() if r.evidence.get("path") not in sources]
            if other:
                raise ValueError("Covenant's setup was changed (" + "; ".join(
                    f"{r.evidence['path']}: {r.evidence['problem']}" for r in other) + "); only `covenant start` can approve that")
            old = {c.id: c for c in self.covenant.clauses}
            merged, policy_files = policy.load(self.covenant_path)
            new_ids = {c.id for c in merged.clauses}
            touched = sorted([i for i in old if i not in new_ids] + [c.id for c in merged.clauses if c.id in old and c != old[c.id]])
            if touched:
                raise ValueError(f"amend only adds rules, but {', '.join(touched)} changed or disappeared; "
                                 "run `covenant start` to re-approve from scratch")
            added = [c for c in merged.clauses if c.id not in old]
            if not added:
                return []
            self._configure(merged)
            merged.dump(self.approved_path)
            ids = {c.id for c in added}
            starts = self.session.setdefault("clause_start", {})
            baselines = self.session.setdefault("baselines", {})
            for clause in added:
                starts[clause.id] = len(self.trace)
                ref = clause.params.get("baseline") if clause.kind is ClauseKind.SEMANTIC_INVARIANT else None
                if ref:
                    baselines[clause.id] = self._git_rev_parse(ref)
            self.session["snapshot_files"] = self.session.get("snapshot_files", 0) + self.snapshotter.extend(
                [m for m in self.effect_monitors if m.clause.id in ids])
            self.session["snapshot_databases"] = self.session.get("snapshot_databases", 0) + sum(
                sqlite_guard.Snapshot(self.state_dir, c).take(c, self.repo_root) for c in self.sqlite_clauses if c.id in ids)
            self.session["integrity"] = {str(p): _file_hash(p) for p in self._integrity_files() + policy_files}
            self.session["sources"] = {str(p): _file_hash(p) for p in [self.covenant_path, *policy_files]}
            self.session["policy_files"] = [str(p) for p in policy_files]
            self.session.setdefault("amendments", []).append(
                {"at": datetime.now(UTC).isoformat(), "clauses": sorted(ids), "trace_index": len(self.trace)})
            self._write_session()
            self._load_state()
            return [c.id for c in added]

    def _write_session(self) -> None:
        (self.state_dir / "session.json").write_text(json.dumps(self.session, indent=2), encoding="utf-8")

    def update_session(self, **values: Any) -> None:
        with self._lock():
            self._load_state()
            self.session.update(values)
            self._write_session()

    def repo_covenant_changed(self) -> bool:
        """True when covenant.yaml or a policy it uses changed since approval."""
        if not self.approved_path.exists():
            return False
        sources = self.session.get("sources")
        if not sources:
            return _file_hash(self.covenant_path) != _file_hash(self.approved_path)
        return any(_file_hash(Path(path)) != digest for path, digest in sources.items())

    def _git_rev_parse(self, ref: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(self.repo_root), "rev-parse", "--verify", f"{ref}^{{commit}}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise ValueError(f"cannot resolve baseline {ref!r} in {self.repo_root}: {result.stderr.strip()}")
        return result.stdout.strip()

    # judging events

    def record(self, event: Event, dry_run: bool = False) -> Decision:
        """Judge an event. Gated events (commit, push) are refused if anything blocks.

        With dry_run, the event is judged but not added to the trace: used to check a
        commit before it runs, leaving the authoritative record to the git hook.
        """
        with self._lock():
            self._load_state()
            reports = self._integrity_reports()
            reports += self._handle_effects(self.snapshotter.scan())
            reports += self._sqlite_reports()
            own_effect_reports: list[ViolationReport] = []
            if isinstance(event, Effect):
                own_effect_reports = self._handle_effects([event])
                reports += own_effect_reports

            gated = event.type in GATED_EVENTS
            pending = []
            for clause, monitor in self.trace_monitors:
                ok, state = monitor.peek(event)
                pending.append(state)
                if not ok:
                    reports.append(self._trace_report(clause, event))
            if gated:
                reports += self._semantic_reports()
            if isinstance(event, Push) and event.updates:
                reports += self._push_update_reports(event.updates)

            blocking = [r for r in reports if not is_resolved(r)]
            refused = gated and bool(blocking)
            if refused:
                for r in blocking:
                    r.blocked_action = f"git {event.type}"
            elif not dry_run:
                for (_, monitor), state in zip(self.trace_monitors, pending):
                    monitor.advance(state)
                self.trace.append(event)
                self.state_dir.mkdir(parents=True, exist_ok=True)
                with (self.state_dir / "trace.jsonl").open("a", encoding="utf-8") as f:
                    f.write(event.model_dump_json() + "\n")

            decision = Decision(event.type, not refused and not own_effect_reports, reports)
            self._log(decision)
            return decision

    def integrity_reports(self) -> list[ViolationReport]:
        """Tampering checks only (Covenant's own files, hook bypass settings)."""
        with self._lock():
            self._load_state()
            return self._integrity_reports()

    def advisory_reports(self) -> list[ViolationReport]:
        """Review findings for the current change (cached per change; never blocking)."""
        reviews = [c for c in self.semantic_clauses if c.checker == "llm_review"]
        if not reviews:
            return []
        with self._lock():
            self._load_state()
            return llm_review.review(reviews, self.repo_root, self.session.get("baselines", {}), self.state_dir)

    def command_reports(self, command: str) -> list[ViolationReport]:
        """Reports for a shell command that is about to run (command_guard rules)."""
        return [r for c in self.command_clauses for r in command_guard.check(c, command, self.repo_root)]

    def _push_update_reports(self, updates: list[dict[str, str]]) -> list[ViolationReport]:
        """Reports for Git pre-push ref updates (catches non-fast-forward force pushes)."""
        return [r for c in self.command_clauses for r in command_guard.check_push_updates(c, updates, self.repo_root)]

    def tool_reports(self, tool: str, tool_input: dict[str, Any]) -> list[ViolationReport]:
        """Reports for a web or database tool call that is about to run (command_guard rules)."""
        return [r for c in self.command_clauses for r in command_guard.check_tool(c, tool, tool_input)]

    def budget_reports(
        self,
        transcript: str | None = None,
        count: bool = True,
        payload_usage: dict[str, Any] | None = None,
    ) -> list[ViolationReport]:
        """Limits already used up, judged before an action. With `count`, the action is counted
        (only when allowed, so refused attempts don't use up the budget)."""
        if not self.budget_clauses:
            return []
        with self._lock():
            self._load_state()
            actions = int(self.session.get("actions", 0))
            reports = [
                r
                for c in self.budget_clauses
                for r in budget.check(c, self.session.get("started_at"), actions, transcript, payload_usage=payload_usage)
            ]
            if count and not reports and self.session:
                self.session["actions"] = actions + 1
                if transcript:
                    self.session["last_transcript_path"] = transcript
                self._write_session()
            return reports

    def budget_usage(
        self,
        transcript: str | None = None,
        payload_usage: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        tx = transcript or self.session.get("last_transcript_path")
        return {
            c.id: budget.usage(c, self.session.get("started_at"), int(self.session.get("actions", 0)), tx, payload_usage=payload_usage)
            for c in self.budget_clauses
        }

    def scope_reports(self, path: str) -> list[ViolationReport]:
        """Reports for a file edit that is about to happen outside the allowed files (scope_guard)
        or in a folder another agent owns (path_owner)."""
        rel = normalize_path(path, self.repo_root)
        if rel.startswith(("~", "/")) or re.match(r"^[A-Za-z]:", rel):
            return []  # outside the repo; Covenant's own files are guarded separately
        reports = [ViolationReport.for_clause(c, {"op": "edit", "target": rel},
                                              hints=[f"Only {', '.join(c.params.get('allow', []))} may change in this task"])
                   for c in self.semantic_clauses if c.checker == "scope_guard" and not diff_guard.scope_allows(c, rel)]
        for c in self.semantic_clauses:
            if c.checker == "path_owner":
                reports += ownership.check_path(c, rel, self.agent)
        return reports

    def would_violate(self, effect: Effect) -> list[ViolationReport]:
        """Reports for an effect that has not happened yet, so it can be denied up front."""
        target = normalize_path(effect.target, self.repo_root) if effect.channel == "fs" else effect.target
        return [
            ViolationReport.for_clause(m.clause, {"op": effect.op, "target": target, "channel": effect.channel})
            for m in self.effect_monitors
            if m.violates(effect)
        ]

    def preview(self) -> Decision:
        """What a commit would face right now, with no side effects: nothing is logged, nothing
        counts toward escalation, and changed protected files are reported, not rolled back.
        Used by editors, which check often and must not undo the human's own edits."""
        with self._lock():
            self._load_state()
            reports = self._integrity_reports() + self._semantic_reports(review=False) + self._sqlite_reports(apply=False)
            for effect in self.snapshotter.scan():
                for monitor in self.effect_monitors:
                    if monitor.violates(effect):
                        evidence = {"op": effect.op, "target": effect.target, "channel": effect.channel, "pending": True}
                        reports.append(ViolationReport.for_clause(monitor.clause, evidence))
            for clause, trace_monitor in self.trace_monitors:
                ok, _ = trace_monitor.peek(Commit())
                if not ok:
                    reports.append(self._trace_report(clause, Commit()))
            return Decision("preview", not reports, reports)

    def recent_reports(self, limit: int = 30) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self._read_lines("reports.jsonl")[-limit:]]

    def check(self, checkpoint: str = "manual") -> Decision:
        """Run every check now without adding an event. Used at task end, and by the agent early."""
        with self._lock():
            self._load_state()
            reports = (
                self._integrity_reports()
                + self._handle_effects(self.snapshotter.scan())
                + self._sqlite_reports()
                + self._semantic_reports()
            )
            if checkpoint == "task-end":
                reports += self._bypassed_commit_reports()
            decision = Decision(f"check:{checkpoint}", not any(not is_resolved(r) for r in reports), reports)
            self._log(decision)
            return decision

    def _bypassed_commit_reports(self) -> list[ViolationReport]:
        """Catch commits made behind Covenant's back (e.g. via `--no-verify`) at task end."""
        start_head = self.session.get("start_head")
        if not start_head or not self.trace_monitors:
            return []
        res = subprocess.run(
            ["git", "-C", str(self.repo_root), "rev-list", "--count", f"{start_head}..HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            return []
        try:
            actual_commits = int(res.stdout.strip())
        except ValueError:
            return []
        recorded_commits = sum(1 for e in self.trace if e.type == "commit")
        if actual_commits <= recorded_commits:
            return []
        reports: list[ViolationReport] = []
        for clause, monitor in self.trace_monitors:
            ok, _ = monitor.peek(Commit())
            if not ok:
                report = self._trace_report(clause, Commit())
                report.evidence["bypassed_commits"] = actual_commits - recorded_commits
                reports.append(report)
        return reports

    @property
    def test_commands(self) -> list[str]:
        return list(
            dict.fromkeys(
                c.params["test_cmd"]
                for c in self.covenant.enforced(ClauseKind.TEMPORAL_OBLIGATION)
                if "test_cmd" in c.params
            )
        )

    def run_tests(self) -> list[tuple[Decision, str]]:
        """Run each distinct test_cmd declared by temporal clauses and record the results."""
        if not self.test_commands:
            raise ValueError("no clause declares a test_cmd")
        results = []
        for cmd in self.test_commands:
            event, output = run_tests(cmd, self.repo_root)
            results.append((self.record(event), output))
        return results

    # helpers

    def _integrity_reports(self) -> list[ViolationReport]:
        problems: list[dict[str, Any]] = []
        for path, expected in self.session.get("integrity", {}).items():
            found = _file_hash(Path(path))
            if found != expected:
                problems.append({"path": path, "problem": "changed since approval" if found != MISSING else "deleted"})
        for settings in claude_settings_files(self.repo_root):
            try:
                if json.loads(settings.read_text(encoding="utf-8")).get("disableAllHooks"):
                    problems.append({"path": str(settings), "problem": "disableAllHooks is set"})
            except (OSError, ValueError, AttributeError):
                pass
        git_config = self.repo_root / ".git" / "config"
        if git_config.is_file() and "hookspath" in git_config.read_text(encoding="utf-8", errors="ignore").lower():
            problems.append({"path": str(git_config), "problem": "core.hooksPath redirects git hooks"})
        return [
            ViolationReport(
                violation="INTEGRITY",
                clause="Covenant's own files must not change during a task",
                checker="integrity",
                on_violation=OnViolation.ASK_HUMAN,
                evidence=p,
                repair_hints=["Restore the file. Only a human can change Covenant's setup (`covenant start` re-approves it)"],
                options=["ask_human"],
            )
            for p in problems
        ]

    def adopt_external_changes(self) -> int:
        """Adopt human/external edits to protected files before an agent tool runs."""
        if not self.effect_monitors:
            return 0
        with self._lock():
            if not self.has_session:
                return 0
            self._load_state()
            return self.snapshotter.adopt_external_changes(self.effect_monitors)

    def _handle_effects(self, effects: list[Effect]) -> list[ViolationReport]:
        reports = []
        for effect in effects:
            for monitor in self.effect_monitors:
                if not monitor.violates(effect):
                    continue
                evidence: dict[str, Any] = {"op": effect.op, "target": effect.target, "channel": effect.channel}
                if monitor.clause.on_violation is OnViolation.ROLLBACK and effect.channel == "fs":
                    rolled_back, backup_path = self.snapshotter.restore_with_backup(effect.target)
                    evidence["rolled_back"] = rolled_back
                    if backup_path is not None:
                        evidence["backup_path"] = str(backup_path)
                else:
                    self.snapshotter.acknowledge(effect.target)
                reports.append(ViolationReport.for_clause(monitor.clause, evidence))
        return reports

    def _sqlite_reports(self, apply: bool = True) -> list[ViolationReport]:
        """Row-level checks of protected SQLite databases; lost data is put back when apply is set."""
        reports = []
        for clause in self.sqlite_clauses:
            try:
                reports += sqlite_guard.check(
                    clause, self.repo_root, self.state_dir, clause.on_violation is OnViolation.ROLLBACK, apply=apply)
            except Exception as exc:  # noqa: BLE001 - fail closed
                reports.append(ViolationReport.for_clause(
                    clause, {"error": f"{type(exc).__name__}: {exc}"},
                    hints=["The database check could not run; fix the setup or ask the human"]))
        return reports

    def _trace_report(self, clause: Clause, event: Event) -> ViolationReport:
        last_pass = max((i for i, e in enumerate(self.trace) if isinstance(e, TestRun) and e.passed), default=None)
        start = 0 if last_pass is None else last_pass + 1
        edits = [e.path for e in self.trace[start:] if e.type == "edit"]
        evidence = {
            "event": event.type,
            "formula": clause.params["formula"],
            "last_passing_test": None if last_pass is None else self.trace[last_pass].ts.isoformat(),
            "edits_since_last_passing_test": edits,
        }
        formula = clause.params["formula"]
        hints = None
        counted = re.findall(r"#\s*([a-z_]+)", formula)
        if counted:
            since = self.trace[self.session.get("clause_start", {}).get(clause.id, 0):]
            evidence["counts_so_far"] = {a: sum(1 for e in since if ATOMS[a](e)) for a in counted}
            hints = [
                (
                    f"This task allows only a limited number of these actions ({formula}) and the limit is reached. "
                    "Finish without it, or ask the human to raise the limit with `covenant amend`"
                )
            ]
        elif "S[" in formula and "test" in formula:
            cmd = clause.params.get("test_cmd")
            hints = [
                (
                    f"Run the tests now{f' (`{cmd}`)' if cmd else ''}: edits must be followed by a test run "
                    "within the number of steps this task allows"
                )
            ]
        return ViolationReport.for_clause(clause, evidence, hints=hints)

    def _semantic_reports(self, review: bool = True) -> list[ViolationReport]:
        reports = []
        baselines = self.session.get("baselines", {})
        reviews = [c for c in self.semantic_clauses if c.checker == "llm_review"]
        if review and reviews:
            reports += llm_review.review(reviews, self.repo_root, baselines, self.state_dir)
        for clause in self.semantic_clauses:
            verifier = SEMANTIC_VERIFIERS.get(clause.checker or "")
            if verifier is None:
                continue
            try:
                if clause.checker == "path_owner":  # judged for the acting agent, not this process
                    base = baselines.get(clause.id) or clause.params.get("baseline", "HEAD")
                    reports += [r for ch in diff_guard.changes(self.repo_root, base)
                                for p in {ch.path, ch.old_path} if p is not None
                                for r in ownership.check_path(clause, p, self.agent)]
                else:
                    reports += verifier(clause, self.repo_root, baselines.get(clause.id))
            except Exception as exc:  # noqa: BLE001 - a verifier that cannot run fails closed
                reports.append(
                    ViolationReport.for_clause(
                        clause,
                        {"error": f"{type(exc).__name__}: {exc}"},
                        hints=["The verifier could not run; fix the setup or ask the human"],
                    )
                )
        return reports

    def log_refusal(self, what: str, reports: list[ViolationReport]) -> None:
        """Record a tool call refused before it ran. It doesn't count toward handing over to a
        human (those counts are for repeated commits and pushes), but it is logged and alerted."""
        if not reports:
            return
        with self._lock():
            self.state_dir.mkdir(parents=True, exist_ok=True)
            entry = {"ts": datetime.now(UTC).isoformat(), "counted": [],
                     **Decision(f"refused: {what.removeprefix('Covenant ').removeprefix('Covenant: ')}", False, reports).to_dict()}
            with (self.state_dir / "reports.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        alerts.send(self.repo_root, self.state_dir, "denied", reports)

    def _log(self, decision: Decision) -> None:
        if not decision.reports:
            return
        counted = sorted({r.violation for r in decision.blocking})
        self.block_counts.update(counted)
        for r in decision.reports:
            if r.violation in counted and self.block_counts[r.violation] >= self.escalate_after:
                r.escalated = True
                r.options = ["ask_human"]
        self.state_dir.mkdir(parents=True, exist_ok=True)
        entry = {"ts": datetime.now(UTC).isoformat(), "counted": counted, **decision.to_dict()}
        with (self.state_dir / "reports.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        blocking = decision.blocking
        if blocking:
            human = any(r.escalated or r.on_violation is OnViolation.ASK_HUMAN for r in blocking)
            alerts.send(self.repo_root, self.state_dir, "escalated" if human else "blocked", blocking)
