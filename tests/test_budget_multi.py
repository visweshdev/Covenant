"""Multi-provider pricing, transcript parsing, and unavailable-telemetry budget tests."""

from __future__ import annotations

import json

import pytest

from covenant.ir import Clause, ClauseKind
from covenant.verifiers import budget


def _budget_clause(**params) -> Clause:
    return Clause(
        id="C1",
        kind=ClauseKind.EFFECT_PROHIBITION,
        source_span="stay within budget",
        checker="budget",
        params=params,
    )


def test_multi_provider_pricing():
    assert budget.price("gpt-5") == (2.0, 10.0, 0.50)
    assert budget.price("gpt-4o-mini") == (0.40, 1.60, 0.10)
    assert budget.price("gemini-2.5-pro") == (1.25, 10.0, 0.31)
    assert budget.price("gemini-2.5-flash") == (0.30, 2.50, 0.075)
    assert budget.price("claude-opus-5-5") == (4.0, 20.0, 0.20)
    assert budget.price("some-unknown-model") == budget.UNKNOWN


def test_codex_rollout_jsonl_transcript(tmp_path):
    log = tmp_path / "codex.jsonl"
    entries = [
        {
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "info": {
                    "model": "gpt-5",
                    "last_token_usage": {"input_tokens": 500_000, "cached_input_tokens": 200_000, "output_tokens": 100_000},
                },
            },
        }
    ]
    log.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")
    # 0.5M * 2.0 + 0.2M * 0.5 + 0.1M * 10.0 = 1.0 + 0.1 + 1.0 = $2.10
    assert budget.estimate_cost(log) == pytest.approx(2.10)
    assert budget.check(_budget_clause(max_cost_usd=2.0), None, 0, str(log))
    assert budget.check(_budget_clause(max_cost_usd=3.0), None, 0, str(log)) == []


def test_gemini_session_json_transcript(tmp_path):
    session = tmp_path / "gemini-session.json"
    data = {
        "stats": {
            "models": {
                "gemini-2.5-pro": {"tokens": {"input": 400_000, "cached": 100_000, "output": 100_000}},
            }
        }
    }
    session.write_text(json.dumps(data), encoding="utf-8")
    # 0.4M * 1.25 + 0.1M * 0.31 + 0.1M * 10.0 = 0.5 + 0.031 + 1.0 = $1.531
    assert budget.estimate_cost(session) == pytest.approx(1.531)


def test_payload_usage_and_cost_unavailable():
    # Direct payload usage dict
    cost = budget.estimate_cost(None, payload_usage={"model": "gemini-2.5-flash", "prompt_tokens": 1_000_000, "completion_tokens": 200_000})
    assert cost == pytest.approx(0.30 + 0.50)

    # Missing telemetry reports cost_unavailable and does not block falsely
    clause = _budget_clause(max_cost_usd=1.0)
    assert budget.estimate_cost(None) is None
    assert budget.check(clause, None, 0, None) == []
    info = budget.usage(clause, None, 0, None)
    assert info["cost_usd"] is None and info["cost_unavailable"] is True
