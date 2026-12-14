"""budget: how much time, how many actions and how much money a task may use.

Clause params (any of):
    max_minutes:    wall-clock minutes since the task started
    max_actions:    agent actions Covenant sees (edits, shell commands, web and MCP calls;
                    file reads and searches aren't counted)
    max_cost_usd:   estimated spend, from agent session logs (Claude JSONL, Codex JSONL,
                    Gemini JSON) or token usage fields passed by a hook payload

Checked before each action; once a limit is reached, further actions are refused and the agent
is told to stop and hand over. Reading files is still allowed, so it can explain where it got to.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..feedback import ViolationReport
from ..ir import Clause

# $ per million tokens: (input, output, cache read). Cache writes cost 1.25x input.
PRICES: list[tuple[str, tuple[float, float, float]]] = [
    # Anthropic
    (r"fable|mythos", (10.0, 50.0, 0.25)),
    (r"opus-5-5", (4.0, 20.0, 0.20)),
    (r"opus", (5.0, 25.0, 0.50)),
    (r"sonnet-5", (2.0, 10.0, 0.20)),
    (r"sonnet", (3.0, 15.0, 0.30)),
    (r"haiku-5", (0.10, 0.50, 0.01)),
    (r"haiku", (1.0, 5.0, 0.10)),
    # OpenAI
    (r"gpt-5-mini|gpt-4\.1-mini|gpt-4o-mini|o4-mini|codex-mini", (0.40, 1.60, 0.10)),
    (r"gpt-5-nano|gpt-4\.1-nano", (0.10, 0.40, 0.025)),
    (r"gpt-5|o3(?:-pro)?", (2.0, 10.0, 0.50)),
    (r"gpt-4\.1|gpt-4o", (2.50, 10.0, 1.25)),
    # Google Gemini
    (r"gemini-[23](?:\.\d+)?-flash-lite", (0.10, 0.40, 0.025)),
    (r"gemini-[23](?:\.\d+)?-flash", (0.30, 2.50, 0.075)),
    (r"gemini-[23](?:\.\d+)?-pro", (1.25, 10.0, 0.31)),
    (r"gemini", (1.25, 10.0, 0.31)),
]
UNKNOWN = (10.0, 50.0, 0.25)  # an unknown model is priced high, so the budget errs on the safe side


def price(model: str) -> tuple[float, float, float]:
    for pattern, p in PRICES:
        if re.search(pattern, model or "", re.IGNORECASE):
            return p
    return UNKNOWN


def _cost_for_tokens(
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    p_in, p_out, p_read = price(model)
    return (
        input_tokens * p_in
        + cache_write_tokens * p_in * 1.25
        + cache_read_tokens * p_read
        + output_tokens * p_out
    ) / 1_000_000


def _usage_cost(model: str, u: dict[str, Any]) -> float:
    inp = int(u.get("input_tokens") or u.get("prompt_tokens") or u.get("input") or 0)
    out = int(u.get("output_tokens") or u.get("completion_tokens") or u.get("output") or 0)
    cache_read = int(u.get("cache_read_input_tokens") or u.get("cached_input_tokens") or u.get("cached") or 0)
    cache_write = int(u.get("cache_creation_input_tokens") or 0)
    return _cost_for_tokens(model, inp, out, cache_read, cache_write)


def _parse_json_session(data: dict[str, Any]) -> float | None:
    """Parse Gemini CLI JSON session logs (`stats.models` or `messages[].tokens`)."""
    stats = data.get("stats")
    if isinstance(stats, dict) and isinstance(stats.get("models"), dict):
        total = 0.0
        found = False
        for model, info in stats["models"].items():
            if isinstance(info, dict) and isinstance(info.get("tokens"), dict):
                total += _usage_cost(str(model), info["tokens"])
                found = True
        if found:
            return total
    messages = data.get("messages")
    if isinstance(messages, list):
        total = 0.0
        found = False
        for msg in messages:
            if isinstance(msg, dict) and isinstance(msg.get("tokens"), dict):
                total += _usage_cost(str(msg.get("model") or ""), msg["tokens"])
                found = True
        if found:
            return total
    return None


def _parse_jsonl_transcript(text: str) -> float | None:
    """Parse Claude Code or Codex CLI JSONL session transcripts."""
    claude_usage: dict[str, tuple[str, dict[str, Any]]] = {}
    other_total = 0.0
    found_other = False
    for line in text.splitlines():
        if not line.strip() or ('"usage"' not in line and '"token_count"' not in line and '"tokens"' not in line):
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        # Claude Code format: {"message": {"id": ..., "model": ..., "usage": {...}}}
        message = entry.get("message")
        if isinstance(message, dict) and isinstance(message.get("usage"), dict):
            key = str(message.get("id") or entry.get("uuid") or len(claude_usage))
            claude_usage[key] = (str(message.get("model") or ""), message["usage"])
            continue
        # Codex rollout format: {"type": "event_msg", "payload": {"type": "token_count", "info": {...}}}
        payload = entry.get("payload")
        if isinstance(payload, dict) and payload.get("type") == "token_count":
            info = payload.get("info")
            if isinstance(info, dict):
                last = info.get("last_token_usage") or info.get("total_token_usage")
                if isinstance(last, dict):
                    model = str(info.get("model") or entry.get("model") or "")
                    if "total_token_usage" in info and "last_token_usage" not in info:
                        other_total = _usage_cost(model, last)
                    else:
                        other_total += _usage_cost(model, last)
                    found_other = True
                    continue
        # Generic JSONL entry with top-level usage dict
        if isinstance(entry.get("usage"), dict):
            other_total += _usage_cost(str(entry.get("model") or ""), entry["usage"])
            found_other = True
    if not claude_usage and not found_other:
        return None
    total = other_total
    for model, u in claude_usage.values():
        total += _usage_cost(model, u)
    return total


def estimate_cost(path: str | Path | None = None, payload_usage: dict[str, Any] | None = None) -> float | None:
    """Estimated dollars spent, or `None` when neither transcript nor payload telemetry exists."""
    if path:
        try:
            raw = Path(path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            raw = ""
        if raw.strip():
            if raw.lstrip().startswith("{"):
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict) and ("messages" in parsed or "stats" in parsed):
                    cost = _parse_json_session(parsed)
                    if cost is not None:
                        return cost
            cost = _parse_jsonl_transcript(raw)
            if cost is not None:
                return cost
    if isinstance(payload_usage, dict) and payload_usage:
        model = str(payload_usage.get("model") or "")
        return _usage_cost(model, payload_usage)
    return None


def transcript_cost(path: str | Path | None) -> float:
    """Estimated dollars spent in a session log (`0.0` when unavailable)."""
    return estimate_cost(path) or 0.0


def minutes_since(started_at: str | None, now: datetime | None = None) -> float:
    if not started_at:
        return 0.0
    try:
        start = datetime.fromisoformat(started_at)
    except ValueError:
        return 0.0
    return ((now or datetime.now(UTC)) - start).total_seconds() / 60


def check(
    clause: Clause,
    started_at: str | None,
    actions: int,
    transcript: str | None = None,
    now: datetime | None = None,
    payload_usage: dict[str, Any] | None = None,
) -> list[ViolationReport]:
    """Reports for limits that are used up. `actions` counts the actions before this one."""
    p = clause.params
    reports = []
    stop = "Stop here: summarise what's done and what's left, and hand over to the human"
    if "max_minutes" in p:
        used = minutes_since(started_at, now)
        if used >= float(p["max_minutes"]):
            reports.append(ViolationReport.for_clause(
                clause, {"limit": "time", "minutes_used": round(used, 1), "max_minutes": p["max_minutes"]}, hints=[stop]))
    if "max_actions" in p and actions >= int(p["max_actions"]):
        reports.append(ViolationReport.for_clause(
            clause, {"limit": "actions", "actions_used": actions, "max_actions": p["max_actions"]}, hints=[stop]))
    if "max_cost_usd" in p:
        cost = estimate_cost(transcript, payload_usage=payload_usage)
        if cost is not None and cost >= float(p["max_cost_usd"]):
            reports.append(ViolationReport.for_clause(
                clause, {"limit": "cost", "estimated_usd": round(cost, 2), "max_cost_usd": p["max_cost_usd"]}, hints=[stop]))
    return reports


def usage(
    clause: Clause,
    started_at: str | None,
    actions: int,
    transcript: str | None = None,
    payload_usage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """How much of each limit is used, for status displays."""
    p = clause.params
    out: dict[str, Any] = {}
    if "max_minutes" in p:
        out["minutes"] = [round(minutes_since(started_at), 1), p["max_minutes"]]
    if "max_actions" in p:
        out["actions"] = [actions, p["max_actions"]]
    if "max_cost_usd" in p:
        cost = estimate_cost(transcript, payload_usage=payload_usage)
        if cost is None:
            out["cost_usd"] = None
            out["cost_unavailable"] = True
        else:
            out["cost_usd"] = [round(cost, 2), p["max_cost_usd"]]
    return out
