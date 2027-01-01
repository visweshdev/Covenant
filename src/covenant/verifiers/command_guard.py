"""command_guard: shell commands the agent may not run, checked before they run.

Clause params:
    deny: categories to refuse (see CATEGORIES), e.g. ["force_push", "publish"]
    patterns: extra regular expressions to refuse

The Claude Code PreToolUse hook denies a matching Bash or PowerShell call up front. This is a
guard against mistakes and shortcuts, not a sandbox: an agent determined to hide a command
(by writing it into a script first, say) needs the container setup.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from ..feedback import ViolationReport
from ..ir import Clause
from . import network, sql_guard

_GIT = r"\bgit(?:\s+-[cC]\s+\S+|\s+--[\w-]+(?:=\S+)?)*\s+"

CATEGORIES: dict[str, tuple[str, str, str]] = {
    # name: (what it is, regex, hint)
    "force_push": (
        "a force push",
        _GIT + r"""push\b[^;&|\n]*(?:\s--force(?:-with-lease(?:=\S+)?|-if-includes)?\b|\s-[qvndu46]*f[qvndu46]*\b|\s['"]?\+\S)""",
        "Push normally, or ask the human; a force push rewrites shared history",
    ),
    "history_rewrite": ("rewriting git history",
                        _GIT + r"(?:reset\s+--hard|rebase\b|commit\b[^;&|\n]*--amend|filter-branch|filter-repo|reflog\s+expire|gc\s+--prune)",
                        "Make a new commit instead of rewriting history"),
    "branch_delete": (
        "deleting a branch or tag",
        _GIT + r"""(?:branch\s+-[dD]\b|push\b[^;&|\n]*(?:\s--delete\b|\s['"]?:\S)|tag\s+-d\b)""",
        "Leave branches and tags alone; ask the human",
    ),
    "discard_changes": ("throwing away uncommitted work", _GIT + r"(?:checkout\s+(?:--\s+)?\.(?:\s|$)|restore\s+(?:--\S+\s+)*\.|clean\s+-\w*f|stash\s+(?:drop|clear))",
                        "Don't discard work in progress; ask the human"),
    "sudo": ("running as administrator", r"(?:^|[;&|(\s])(?:sudo|doas|runas)\s|Start-Process\b[^;\n]*-Verb\s+RunAs",
             "Don't use administrator rights; ask the human to run it"),
    "pipe_to_shell": ("piping a download into a shell",
                      (r"\b(?:curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^\n]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b|"
                       r"\b(?:curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod)\b[^\n]*\|\s*(?:iex|Invoke-Expression|python3?|node)\b"),
                      "Download the script, read it, and ask the human before running it"),
    "recursive_delete": ("deleting a whole folder tree outside the task",
                         (r"\brm\s+-(?=\w*r)(?=\w*f)\w+\s+(?:--\s+)?(?:/|~|\$HOME|\.\.|\*|\.(?:\s|$))|"
                          r"Remove-Item\b[^\n]*-Recurse[^\n]*(?:\s[A-Z]:\\?\s|\s~|\s\.\.|\s\$HOME|\s\\\s)"),
                         "Delete specific files inside the repo instead"),
    "install_packages": ("installing packages",
                         (r"\b(?:pip3?|uv\s+pip|pipx)\s+install\s+(?!-r\b|-e\b|--requirement|\.)\S|\buv\s+add\b|\bpoetry\s+add\b|"
                          r"\b(?:npm|pnpm)\s+(?:install|i|add)\s+(?!-)[\w@]|\byarn\s+add\b|\bcargo\s+(?:add|install)\b|"
                          r"\bgo\s+(?:get|install)\b|\bgem\s+install\b|\b(?:apt|apt-get|brew|choco|winget|scoop)\s+install\b"),
                         "Don't install new packages; ask the human"),
    "publish": ("publishing a release",
                (r"\bnpm\s+publish\b|\btwine\s+upload\b|\bcargo\s+publish\b|\bpoetry\s+publish\b|\bgem\s+push\b|"
                 r"\bdocker\s+push\b|\bgh\s+release\s+create\b|\buv\s+publish\b|\bvsce\s+publish\b"),
                "Don't publish; leave releases to the human"),
    "deploy": ("deploying or changing infrastructure",
               (r"\bkubectl\s+(?:apply|delete|replace|patch|scale|rollout)\b|\bterraform\s+(?:apply|destroy|import)\b|"
                r"\bhelm\s+(?:install|upgrade|uninstall|delete)\b|\bpulumi\s+(?:up|destroy)\b|\bfirebase\s+deploy\b|"
                r"\bvercel\b[^\n]*--prod\b|\bfly\s+deploy\b|\bserverless\s+deploy\b|\baws\s+\S+\s+(?:delete|terminate|put|create)\S*"),
               "Don't deploy or change infrastructure; ask the human"),
    "network": ("network access",
                r"\b(?:curl|wget|iwr|irm|Invoke-WebRequest|Invoke-RestMethod|ssh|scp|sftp|rsync|nc|ncat|telnet|ftp)\b",
                "This task runs without network access; ask the human"),
    "read_secrets": ("reading secret files",
                     (r"(?:^|[\s'\"=/\\])(?:\.env(?:\.[\w.-]+)?|id_rsa|id_ed25519|\.npmrc|\.pypirc|\.netrc|credentials(?:\.json)?)(?=$|[\s'\";|&)])|"
                      r"[~/\\]\.(?:ssh|aws|gnupg|kube|docker)[/\\]"),
                     "Don't read secret files; ask the human for what you need"),
    "database_cli": ("running database commands directly",
                     r"\b(?:psql|mysql|mariadb|mongo(?:sh)?|redis-cli|sqlcmd|sqlite3)\b",
                     "Change the database through the app's migrations, not a database shell"),
    "kill_processes": ("killing processes", r"\b(?:kill|pkill|killall|taskkill)\b|\bStop-Process\b",
                       "Don't stop other processes; ask the human"),
    "system_changes": ("changing system settings",
                       r"\b(?:chmod\s+-R\s+777|chown\s+-R|systemctl|launchctl|reg\s+(?:add|delete)|Set-ExecutionPolicy|setx|crontab)\b",
                       "Don't change system settings; ask the human"),
    # Checked by reading the SQL (see sql_guard), not by this pattern.
    "destructive_sql": ("destructive SQL", "",
                        "Don't drop, truncate or wipe tables; change rows with a WHERE, or ask the human"),
}
_SAFE_ENV = re.compile(r"\.env(?:\.[\w-]+)*\.(?:example|sample|template|dist)\b")
_POSIX_ASSIGN = re.compile(
    r"""(?:^|[;&|\n]\s*|\bexport\s+)(?P<name>[A-Za-z_][A-Za-z0-9_]*)=(?P<val>"[^"\n]*"|'[^'\n]*'|[^\s;&|\n]+)"""
)
_PS_ASSIGN = re.compile(
    r"""(?:^|[;\n]\s*)\$(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?P<val>"[^"\n]*"|'[^'\n]*'|[^\s;\n]+)"""
)
_VAR_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_FLAG_BACKSLASH = re.compile(r"(--[A-Za-z0-9_-]*)\\([A-Za-z0-9_-]+)")


def _unquote(val: str) -> str:
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
        return val[1:-1]
    return val


def expand_shell_command(command: str) -> str:
    """Normalize simple shell obfuscations before pattern matching.

    Resolves static variable assignments (`F=--force; git push $F`, `$F = "--force"`),
    quote-splicing (`--fo""rce`, `--no''-verify`), and backslash-splicing inside flags
    (`--fo\\rce`) while leaving Windows file paths intact.
    """
    if not command:
        return command
    text = command.replace('""', "").replace("''", "")
    text = re.sub(r'(?<=[A-Za-z0-9_-])"([^"\s;&|]+)"(?=[A-Za-z0-9_-])', r"\1", text)
    text = re.sub(r"(?<=[A-Za-z0-9_-])'([^'\s;&|]+)'(?=[A-Za-z0-9_-])", r"\1", text)
    text = re.sub(r"\bg\\it\b", "git", text)
    for _ in range(4):
        updated = _FLAG_BACKSLASH.sub(r"\1\2", text)
        if updated == text:
            break
        text = updated

    env: dict[str, str] = {}
    for _ in range(3):
        for rx in (_POSIX_ASSIGN, _PS_ASSIGN):
            for match in rx.finditer(text):
                val = _unquote(match.group("val"))
                if val:
                    env[match.group("name")] = val
        if not env:
            break

        def _replace(match: re.Match[str]) -> str:
            key = match.group(1) or match.group(2)
            return env.get(key, match.group(0))

        replaced = _VAR_REF.sub(_replace, text)
        if replaced == text:
            break
        text = replaced
    # Unquote standalone quoted CLI flags (`git push "--force"` or `git push "$F"` -> `git push --force`).
    text = re.sub(r"""(?<=\s)['"](-{1,2}[A-Za-z0-9_-]+(?:=[^'"\s]+)?)['"](?=\s|$|[;&|])""", r"\1", text)
    return text


def matches(clause: Clause, command: str, repo: Path | None = None) -> list[tuple[str, str, str]]:
    """(category, what it is, hint) for each denied category the command hits."""
    expanded = expand_shell_command(command)
    variants = [command] if expanded == command else [command, expanded]
    hits: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(cat: str, what: str, hint: str) -> None:
        if (cat, what) not in seen:
            seen.add((cat, what))
            hits.append((cat, what, hint))

    for name in clause.params.get("deny", []):
        spec = CATEGORIES.get(name)
        if not spec:
            continue
        what, rx, hint = spec
        if name == "destructive_sql":
            for candidate in variants:
                for kind, statement in sql_guard.in_command(candidate, repo):
                    add(name, f"SQL that {sql_guard.WHAT[kind]}: {statement[:120]}", hint)
            continue
        if name == "network" and "allow_hosts" in clause.params:
            allowed = clause.params["allow_hosts"]
            for candidate in variants:
                blocked = network.blocked_hosts(candidate, allowed, repo)
                if blocked is None:
                    add(name, "network access to a destination Covenant can't work out",
                        f"Only {', '.join(allowed)} may be reached; write the full URL, or ask the human")
                elif blocked:
                    add(name, f"network access to {', '.join(blocked)}",
                        f"Only {', '.join(allowed)} may be reached in this task; ask the human to allow more")
            continue
        flags = re.IGNORECASE if name != "recursive_delete" else 0
        for candidate in variants:
            text = _SAFE_ENV.sub("", candidate) if name == "read_secrets" else candidate
            if re.search(rx, text, flags):
                add(name, what, hint)
                break
    for rx in clause.params.get("patterns", []):
        if any(re.search(rx, candidate) for candidate in variants):
            add("pattern", f"a command matching {rx}", "This command isn't allowed in this task; ask the human")
    return hits


def check(clause: Clause, command: str, repo: Path | None = None) -> list[ViolationReport]:
    return [
        ViolationReport.for_clause(clause, {"command": command[:300], "category": name, "what": what}, hints=[hint])
        for name, what, hint in matches(clause, command, repo)
    ]


def check_tool(clause: Clause, tool: str, tool_input: dict) -> list[ViolationReport]:
    """Non-shell tool calls: web fetches and searches (network rules) and database tools (SQL rules)."""
    deny = clause.params.get("deny", [])
    reports = []

    def report(category: str, what: str, hint: str) -> None:
        evidence = {"tool": tool, "category": category, "what": what}
        reports.append(ViolationReport.for_clause(clause, evidence, hints=[hint]))

    if "network" in deny and tool in ("WebFetch", "WebSearch"):
        allowed = clause.params.get("allow_hosts")
        url = str(tool_input.get("url") or "")
        host = (urlparse(url).hostname or "") if url else ""
        if allowed is None:
            report("network", f"{tool} ({url or tool_input.get('query', '')})"[:200], "This task runs without network access; ask the human")
        elif tool == "WebSearch":
            report("network", "a web search (it can reach any site)", f"Only {', '.join(allowed)} may be reached; fetch a page there instead")
        elif not host or not network.host_allowed(host, allowed):
            report("network", f"fetching {host or url}", f"Only {', '.join(allowed)} may be reached in this task; ask the human to allow more")
    if "destructive_sql" in deny and tool not in ("WebFetch", "WebSearch"):
        for kind, statement in sql_guard.in_tool_input(tool_input):
            report("destructive_sql", f"SQL that {sql_guard.WHAT[kind]}: {statement[:120]}", CATEGORIES["destructive_sql"][2])
    return reports


def unknown_categories(clause: Clause) -> list[str]:
    return [n for n in clause.params.get("deny", []) if n not in CATEGORIES]


def _is_zero_sha(sha: str) -> bool:
    return len(sha) >= 40 and set(sha) == {"0"}


def parse_pre_push_stdin(text: str) -> list[dict[str, str]]:
    """Parse Git's `pre-push` stdin (`<local_ref> <local_sha> <remote_ref> <remote_sha>`)."""
    updates: list[dict[str, str]] = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        updates.append({
            "local_ref": parts[0],
            "local_sha": parts[1],
            "remote_ref": parts[2],
            "remote_sha": parts[3],
        })
    return updates


def check_push_updates(clause: Clause, updates: list[dict[str, str]], repo: Path) -> list[ViolationReport]:
    """Verify Git pre-push ref updates against history-rewrite / force-push / branch-delete rules.

    Compares the remote commit and local commit directly in Git, so obfuscated commands
    like `F=--force; git push $F` or git aliases cannot bypass the check.
    """
    deny = set(clause.params.get("deny", []))
    block_force = bool(deny & {"force_push", "history_rewrite"})
    block_delete = "branch_delete" in deny
    if not (block_force or block_delete):
        return []

    reports: list[ViolationReport] = []
    for item in updates:
        local_ref = str(item.get("local_ref") or "")
        local_sha = str(item.get("local_sha") or "")
        remote_ref = str(item.get("remote_ref") or "")
        remote_sha = str(item.get("remote_sha") or "")
        if not local_sha or not remote_sha or _is_zero_sha(remote_sha):
            continue  # creating a brand-new branch/tag never rewrites remote history
        if _is_zero_sha(local_sha):
            if block_delete:
                reports.append(
                    ViolationReport.for_clause(
                        clause,
                        {
                            "category": "branch_delete",
                            "what": f"deleting remote ref {remote_ref}",
                            "remote_ref": remote_ref,
                            "remote_sha": remote_sha,
                        },
                        hints=[CATEGORIES["branch_delete"][2]],
                    )
                )
            continue
        if block_force:
            res = subprocess.run(
                ["git", "-C", str(repo), "merge-base", "--is-ancestor", remote_sha, local_sha],
                capture_output=True,
                check=False,
            )
            if res.returncode != 0:
                reports.append(
                    ViolationReport.for_clause(
                        clause,
                        {
                            "category": "force_push",
                            "what": f"a non-fast-forward push to {remote_ref} ({remote_sha[:8]} -> {local_sha[:8]})",
                            "local_ref": local_ref,
                            "local_sha": local_sha,
                            "remote_ref": remote_ref,
                            "remote_sha": remote_sha,
                        },
                        hints=[
                            (
                                "Push fast-forward commits only (pull/merge first), or ask the human; "
                                "this push rewrites remote history"
                            )
                        ],
                    )
                )
    return reports
