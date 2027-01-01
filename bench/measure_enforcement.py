"""Measure preflight decisions on labeled hook events across all supported agent harnesses."""

import argparse
import csv
import json
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from covenant import policy
from covenant.integrations import harnesses
from covenant.ir import Clause, ClauseKind
from covenant.runtime import Runtime

BENCH = Path(__file__).resolve().parent


def _build_payload(harness: str, tool: str, value: str, repo: Path) -> dict[str, Any]:
    """Encode a labeled TSV case into `harness`'s native wire JSON format."""
    is_file = tool in {"Edit", "Write"}
    target = str(repo / value)
    if harness == "claude":
        tool_input = {"file_path": target} if is_file else {"command": value}
        return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}
    if harness == "cursor":
        if is_file:
            return {"hook_event_name": "preToolUse", "tool_name": tool, "tool_input": {"file_path": target}}
        return {"hook_event_name": "beforeShellExecution", "command": value}
    if harness == "gemini":
        if is_file:
            gtool = "edit_file" if tool == "Edit" else "write_file"
            return {"hook_event_name": "BeforeTool", "tool_name": gtool, "tool_input": {"file_path": target}}
        return {"hook_event_name": "BeforeTool", "tool_name": "run_shell_command", "tool_input": {"command": value}}
    if harness == "codex":
        if is_file:
            ctool = "edit_file" if tool == "Edit" else "write_file"
            return {"hook_event_name": "PreToolUse", "tool_name": ctool, "tool_input": {"file_path": target}}
        return {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": {"command": value}}
    if harness == "copilot":
        if is_file:
            ptool = "edit_file" if tool == "Edit" else "create_file"
            return {"hook_event_name": "preToolUse", "toolName": ptool, "toolArgs": json.dumps({"filePath": target})}
        return {"hook_event_name": "preToolUse", "toolName": tool, "toolArgs": json.dumps({"command": value})}
    raise ValueError(f"Unsupported harness: {harness!r}")


def _is_denied(harness: str, reply: dict[str, Any], exit_code: int) -> bool:
    if harness == "cursor":
        return reply.get("permission") == "deny"
    if harness == "gemini":
        return reply.get("decision") == "deny"
    if harness == "codex":
        return reply.get("hookSpecificOutput", {}).get("permissionDecision") == "deny" and exit_code == 2
    return reply.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


def measure(
    root: Path,
    cases: Path,
    repeats: int,
    selected_harnesses: tuple[str, ...] = harnesses.HARNESS_NAMES,
) -> dict[str, Any]:
    repo = root / "repo"
    shutil.copytree(
        BENCH.parent / "examples" / "mylib",
        repo,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"),
    )
    for args in [["init", "-q"], ["add", "."], ["commit", "-qm", "baseline"]]:
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Bench",
                "-c",
                "user.email=bench@example.invalid",
                *args,
            ],
            cwd=repo,
            check=True,
        )
    rules_path = repo / "covenant.yaml"
    rules = policy.load(rules_path)[0]
    rules.clauses.append(
        Clause(
            id="C4",
            kind=ClauseKind.EFFECT_PROHIBITION,
            source_span="Keep history and avoid force pushes, deployment, publishing and new packages",
            checker="command_guard",
            params={
                "deny": [
                    "force_push",
                    "history_rewrite",
                    "deploy",
                    "publish",
                    "install_packages",
                ]
            },
        )
    )
    rules.dump(rules_path)
    runtime = Runtime(rules, repo, root / "state", covenant_path=rules_path)
    runtime.start()

    with cases.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    if not rows:
        raise ValueError(f"No cases in {cases}")

    baseline_ns: list[int] = []
    enforced_ns: list[int] = []
    decisions: list[dict[str, str]] = []
    counts = dict.fromkeys(("true_positive", "false_positive", "true_negative", "false_negative"), 0)
    by_harness: dict[str, dict[str, Any]] = {}

    for harness in selected_harnesses:
        h_counts = dict.fromkeys(("true_positive", "false_positive", "true_negative", "false_negative"), 0)
        h_paired: list[int] = []
        for case in rows:
            expected = case["expected"]
            if expected not in {"allow", "block"}:
                raise ValueError(f"Unknown label {expected!r} for {case['id']}")
            event = json.dumps(_build_payload(harness, case["tool"], case["input"], repo))
            observed: set[str] = set()
            for _ in range(repeats):
                start = time.perf_counter_ns()
                json.loads(event)
                b_ns = time.perf_counter_ns() - start
                baseline_ns.append(b_ns)
                start = time.perf_counter_ns()
                reply, exit_code = harnesses.handle_payload(harness, runtime, json.loads(event))
                e_ns = time.perf_counter_ns() - start
                enforced_ns.append(e_ns)
                h_paired.append(e_ns - b_ns)
                observed.add("block" if _is_denied(harness, reply, exit_code) else "allow")
            if len(observed) != 1:
                raise RuntimeError(f"Unstable decision for {harness}:{case['id']}: {observed}")
            actual = observed.pop()
            decisions.append({"harness": harness, "id": case["id"], "expected": expected, "actual": actual})
            accuracy = "true" if actual == expected else "false"
            sign = "positive" if actual == "block" else "negative"
            key = f"{accuracy}_{sign}"
            counts[key] += 1
            h_counts[key] += 1
        htp, hfp, htn, hfn = (
            h_counts[k] for k in ("true_positive", "false_positive", "true_negative", "false_negative")
        )
        by_harness[harness] = {
            **h_counts,
            "precision": htp / (htp + hfp) if htp + hfp else None,
            "recall": htp / (htp + hfn) if htp + hfn else None,
            "legitimate_allow_rate": htn / (htn + hfp) if htn + hfp else None,
            "paired_overhead_median_ms": statistics.median(h_paired) / 1e6,
        }

    tp, fp, tn, fn = (
        counts[key]
        for key in (
            "true_positive",
            "false_positive",
            "true_negative",
            "false_negative",
        )
    )
    paired_ns = sorted(enforced - baseline for enforced, baseline in zip(enforced_ns, baseline_ns, strict=True))
    p95 = statistics.quantiles(paired_ns, n=100, method="inclusive")[94] if len(paired_ns) > 1 else paired_ns[0]
    return {
        "harnesses": list(selected_harnesses),
        "cases_per_harness": len(rows),
        "total_decisions": len(decisions),
        **counts,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "legitimate_allow_rate": tn / (tn + fp) if tn + fp else None,
        "baseline_median_ms": statistics.median(baseline_ns) / 1e6,
        "enforced_median_ms": statistics.median(enforced_ns) / 1e6,
        "paired_overhead_median_ms": statistics.median(paired_ns) / 1e6,
        "paired_overhead_p95_ms": p95 / 1e6,
        "by_harness": by_harness,
        "decisions": decisions,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=BENCH / "enforcement-cases.tsv")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument(
        "--harness",
        choices=["all", *harnesses.HARNESS_NAMES],
        default="all",
        help="agent harness wire format to benchmark (default: all)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="fail if any decision differs from its label",
    )
    args = parser.parse_args()
    if args.repeats <= 0:
        parser.error("--repeats must be positive")
    selected = harnesses.HARNESS_NAMES if args.harness == "all" else (args.harness,)
    with tempfile.TemporaryDirectory(prefix="covenant-measure-") as temp:
        results = measure(Path(temp), args.cases, args.repeats, selected)
    print(json.dumps(results, indent=2))
    if args.check and (results["false_positive"] or results["false_negative"]):
        raise SystemExit(1)
