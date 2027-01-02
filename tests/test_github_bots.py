"""Validation and security regression tests for repo GitHub Actions bots and PR Covenant policy."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from covenant.ir import ClauseStatus, Covenant
from covenant.validate import validate

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
PR_COVENANT = REPO_ROOT / ".github" / "covenant.yaml"


def _load_yaml(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _workflow_scripts(data: dict) -> list[str]:
    scripts: list[str] = []
    for job in (data.get("jobs") or {}).values():
        for step in job.get("steps") or []:
            if "actions/github-script" in str(step.get("uses", "")):
                script = (step.get("with") or {}).get("script")
                if isinstance(script, str):
                    scripts.append(script)
    return scripts


def test_repo_pr_covenant_is_valid_and_enforced() -> None:
    cov = Covenant.load(PR_COVENANT)
    errors = validate(cov, REPO_ROOT)
    assert errors == []
    assert len(cov.clauses) >= 5
    assert all(c.status == ClauseStatus.ENFORCED for c in cov.clauses)


def test_bot_workflows_parse_and_follow_security_invariants() -> None:
    pr_bot = _load_yaml(WORKFLOWS / "pr-bot.yml")
    issue_claim = _load_yaml(WORKFLOWS / "issue-claim.yml")
    pr_format = _load_yaml(WORKFLOWS / "pr-format.yml")
    maintenance = _load_yaml(WORKFLOWS / "covebot-maintenance.yml")
    ci = _load_yaml(WORKFLOWS / "ci.yml")

    # Minimal explicit permissions on bot workflows.
    assert pr_bot["permissions"] == {"pull-requests": "write", "issues": "write"}
    assert issue_claim["permissions"] == {"issues": "write"}
    assert pr_format["permissions"] == {"contents": "write", "pull-requests": "write", "issues": "write"}
    assert maintenance["permissions"] == {"contents": "write", "pull-requests": "write", "issues": "write"}

    # pr-bot must use workflow_run (not blocked pull_request_target) and never check out or run PR code.
    pr_bot_on = pr_bot.get("on") or pr_bot.get(True) or {}
    assert "workflow_run" in pr_bot_on and "pull_request_target" not in pr_bot_on
    for job in pr_bot["jobs"].values():
        for step in job["steps"]:
            assert "checkout" not in str(step.get("uses", "")).lower()
            assert "run" not in step

    # /format must be gated to repo maintainers before checking out PR branches.
    format_if = str(pr_format["jobs"]["format-pr"].get("if", ""))
    assert "OWNER" in format_if and "author_association" in format_if

    # Never interpolate untrusted github.event.* expressions directly into JS script bodies.
    for wf in (pr_bot, issue_claim, pr_format, maintenance):
        scripts = _workflow_scripts(wf)
        assert scripts, "expected at least one github-script step"
        for script in scripts:
            assert "${{" not in script

    # CI workflow includes the Covenant PR dogfood job.
    assert "covenant" in ci["jobs"]
    cov_steps = ci["jobs"]["covenant"]["steps"]
    assert any(".github/covenant.yaml" in str(s.get("run", "")) for s in cov_steps)


@pytest.mark.parametrize(
    "workflow_name",
    ["issue-claim.yml", "pr-bot.yml", "pr-format.yml", "covebot-maintenance.yml"],
)
def test_bot_workflow_javascript_syntax(workflow_name: str, tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    wf = _load_yaml(WORKFLOWS / workflow_name)
    for idx, script in enumerate(_workflow_scripts(wf)):
        js_file = tmp_path / f"{workflow_name}-{idx}.js"
        js_file.write_text(f"async function __check(github, context, core) {{\n{script}\n}}\n", encoding="utf-8")
        res = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True, check=False)
        assert res.returncode == 0, f"JS syntax error in {workflow_name}: {res.stderr}"
