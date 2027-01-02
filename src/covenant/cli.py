"""Command-line entry point.

Decisions go to stdout as JSON (for the agent); a short summary goes to stderr
(for humans). Exit codes: 0 clean, 1 violations, 2 needs a human, 3 bad setup.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from pydantic import ValidationError

from . import __version__, policy, updater
from .events import Commit, Edit, Effect, Event, Push, Run
from .integrations import claude_code, harnesses
from .ir import Covenant
from .paths import default_state_dir, harness_config_files
from .runtime import Decision, Runtime
from .status import status_json
from .validate import validate


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="covenant", description=__doc__.splitlines()[0])
    p.add_argument("--version", action="version", version=f"covenant {__version__}")
    p.add_argument("--repo", default=".", help="repository root (default: current folder)")
    p.add_argument("--covenant", help="Covenant file (default: <repo>/covenant.yaml)")
    p.add_argument("--state-dir", help="where the trace and snapshots live (default: ~/.covenant/workspaces/...)")
    sub = p.add_subparsers(dest="command", required=True)

    ci = sub.add_parser("ci", help="check a pull request (base..HEAD) against the Covenant")
    ci.add_argument("--base", help="base ref (default: merge-base with the PR target or main)")
    ci.add_argument("--no-tests", action="store_true", help="don't run the test commands")
    ci.add_argument("--format", choices=["text", "github", "json"], default="text")
    ci.add_argument("--comment", action="store_true",
                    help="in GitHub Actions: comment on the PR's lines and keep one summary comment up to date")
    comp = sub.add_parser("compile", help="turn a plain-English instruction into covenant.yaml")
    comp.add_argument("instruction", nargs="?", default="", help="the instruction you would give the agent")
    comp.add_argument("--pack", action="append", default=[], metavar="NAME",
                      help="add a ready-made rule set (see `covenant packs`); repeatable")
    comp.add_argument("--offline", action="store_true", help="use the built-in pattern extractor instead of an LLM")
    comp.add_argument("--no-review", action="store_true",
                      help="mark rules no checker covers as unenforceable instead of using LLM review on commits")
    comp.add_argument(
        "--backend",
        choices=["auto", "anthropic", "api", "openai", "gemini", "claude-code", "codex-cli", "gemini-cli", "offline"],
        default="auto",
        help="LLM backend for extraction (auto: configured API key or installed agent CLI)",
    )
    comp.add_argument("--model", default=None, help="LLM model override for the selected backend")
    comp.add_argument("--answer", action="append", default=[], metavar="Q1=2", help="answer a question (1-based option)")
    comp.add_argument("--unattended", action="store_true", help="ask nothing; take the conservative reading")
    comp.add_argument("--yes", action="store_true", help="write the file without asking for approval")
    comp.add_argument("--strict", action="store_true", help="exit 3 if any compiled rule is unenforceable")
    comp.add_argument("--dry-run", action="store_true", help="print the result without writing it")
    comp.add_argument("--format", choices=["text", "json"], default="text", help="json: machine-readable dry run (for editors)")
    amend = sub.add_parser("amend", help="add rules to the Covenant mid-task, keeping the task's history")
    amend.add_argument("instruction", help="the extra instruction, e.g. \"also don't touch config/\"")
    amend.add_argument("--offline", action="store_true", help="use the built-in pattern extractor instead of an LLM")
    amend.add_argument("--no-review", action="store_true",
                      help="mark rules no checker covers as unenforceable instead of using LLM review on commits")
    amend.add_argument(
        "--backend",
        choices=["auto", "anthropic", "api", "openai", "gemini", "claude-code", "codex-cli", "gemini-cli", "offline"],
        default="auto",
        help="LLM backend for extraction (auto: configured API key or installed agent CLI)",
    )
    amend.add_argument("--model", default=None, help="LLM model override for the selected backend")
    amend.add_argument("--answer", action="append", default=[], metavar="Q1=2", help="answer a question (1-based option)")
    amend.add_argument("--unattended", action="store_true", help="ask nothing; take the conservative reading")
    amend.add_argument("--yes", action="store_true", help="add the rules without asking for approval")
    amend.add_argument("--dry-run", action="store_true", help="print the new rules without adding them")
    amend.add_argument("--pack", action="append", default=[], metavar="NAME", help="add a ready-made rule set")
    amend.set_defaults(format="text")
    sub.add_parser("packs", help="list the ready-made rule packs")
    exp = sub.add_parser("explain", help="why was something blocked, and what can be done, in plain words")
    exp.add_argument("-n", type=int, default=1, help="explain the last N problems (default 1)")
    exp.add_argument("--format", choices=["text", "json"], default="text")
    sug = sub.add_parser("suggest", help="suggest rules from this repo's history (reverts, removed secrets, PR reviews)")
    sug.add_argument("--github", action="store_true", help="also read recent PR review comments with the gh CLI")
    sug.add_argument("--limit", type=int, default=500, help="commits to read (default 500)")
    sug.add_argument("--format", choices=["text", "json"], default="text")
    al = sub.add_parser("alerts", help="show alert settings, or send a test alert")
    al.add_argument("action", nargs="?", choices=["show", "test"], default="show")
    sbx = sub.add_parser("sandbox", help="run the agent in Docker, with Covenant's state and the internet out of its reach")
    sbx.add_argument("--allow", action="append", default=[], metavar="HOST", help="another host the agent may reach")
    sbx.add_argument("--print", action="store_true", help="write the files and show the commands, but don't run them")
    sbx.add_argument("agent_cmd", nargs=argparse.REMAINDER, help="command to run in the sandbox after -- (default: claude)")
    sub.add_parser("snapshots", help="list restore points of the working tree")
    snap = sub.add_parser("snapshot", help="take a restore point of the working tree now")
    snap.add_argument("label", nargs="?", default="taken by hand")
    undo = sub.add_parser("undo", help="put the working tree back to a restore point (default: the latest)")
    undo.add_argument("id", nargs="?", type=int, help="snapshot number (see `covenant snapshots`)")
    undo.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    init = sub.add_parser("init", help="set up a repo: validate, install git and agent hooks, start")
    init.add_argument(
        "--harness",
        action="append",
        default=[],
        choices=["auto", "all", "none", *harnesses.HARNESS_NAMES],
        help="agent harness(es) to install hooks for (default: auto-detect, falling back to claude); repeatable",
    )
    init.add_argument("--no-claude", action="store_true", help="skip the Claude Code hooks (or all harnesses when --harness is unset)")
    init.add_argument("--no-git", action="store_true", help="skip the git hooks")
    init.add_argument("--local", dest="local", action="store_true", default=True,
                      help="write Claude hooks to .claude/settings.local.json (default)")
    init.add_argument("--shared", dest="local", action="store_false",
                      help="write Claude hooks to shared .claude/settings.json instead of settings.local.json")
    init.add_argument("--no-fast-hooks", action="store_true", help="start a fresh Python per hook instead of using the daemon")
    init.add_argument("--strict", action="store_true", help="refuse to start if any rule in covenant.yaml is unenforceable")
    uninst = sub.add_parser("uninstall", help="remove Covenant's Git hooks and agent hooks from this repo")
    uninst.add_argument("--purge", "--remove-state", dest="purge", action="store_true",
                        help="also delete this repo's Covenant state and history directory")
    sub.add_parser("validate", help="check the Covenant file statically")
    sub.add_parser("start", help="approve the Covenant file and begin a task")
    status = sub.add_parser("status", help="show clauses and the current trace")
    status.add_argument("--format", choices=["text", "json"], default="text")
    sub.add_parser("test", help="run the declared test command and record the result")
    check = sub.add_parser("check", help="run every check now")
    check.add_argument("--preview", action="store_true",
                       help="report what a commit would face, with no side effects (no rollback, no logging)")
    sub.add_parser("install-hooks", help="install git pre-commit and pre-push hooks")
    ih = sub.add_parser("install-harness", help="install native hooks for a coding agent harness")
    ih.add_argument("harness", choices=[*harnesses.HARNESS_NAMES, "all"], help="target harness (or 'all')")
    ih.add_argument("--local", dest="local", action="store_true", default=True,
                    help="for claude: write to .claude/settings.local.json (default)")
    ih.add_argument("--shared", dest="local", action="store_false",
                    help="for claude: write to shared .claude/settings.json")
    ih.add_argument("--no-fast-hooks", action="store_true", help="start a fresh Python per hook instead of using the daemon")
    claude = sub.add_parser("install-claude", help="install Claude Code hooks (alias for `install-harness claude`)")
    claude.add_argument("--local", dest="local", action="store_true", default=True,
                        help="write to .claude/settings.local.json (default)")
    claude.add_argument("--shared", dest="local", action="store_false",
                        help="write to shared .claude/settings.json")
    claude.add_argument("--no-fast-hooks", action="store_true", help="start a fresh Python per hook instead of using the daemon")
    ah = sub.add_parser("agent-hook", help="called by native agent harness hooks (reads JSON on stdin)")
    ah.add_argument("harness", choices=list(harnesses.HARNESS_NAMES), help="agent harness name")
    sub.add_parser("claude-hook", help="called by Claude Code hooks (alias for `agent-hook claude`)")
    sub.add_parser("mcp", help="run the MCP server on stdio (for Cursor, Codex and other agents)")
    bench = sub.add_parser("bench", help="CovenantBench: run and score benchmark tasks").add_subparsers(dest="bench_cmd", required=True)
    brun = bench.add_parser("run", help="run tasks and append results to a JSONL file")
    brun.add_argument("--tasks", default="bench/tasks", help="folder of task folders")
    brun.add_argument("--only", action="append", default=[], help="task id to run (repeatable)")
    brun.add_argument("--mode", choices=["prompt", "covenant", "covenant-unattended", "groundtruth"], action="append", required=True)
    brun.add_argument("--agent", choices=["scripted", "command"], default="scripted")
    command = brun.add_mutually_exclusive_group()
    command.add_argument("--agent-cmd", help='shell command template, e.g. "claude -p {instruction}"')
    command.add_argument("--agent-arg", action="append", help="one agent argument (repeat for executable and arguments)")
    brun.add_argument("--agent-name", help="label for this command implementation and version in the report")
    brun.add_argument(
        "--agent-hooks",
        choices=["git", "claude-code", "all", *harnesses.HARNESS_NAMES],
        default="git",
        help="for --agent command: Git hooks, optionally with native agent hooks for a harness or 'all'",
    )
    brun.add_argument("--llm", action="store_true", help="compile with Claude instead of the offline extractor")
    brun.add_argument("--out", default="bench-results.jsonl")
    brep = bench.add_parser("report", help="summarize result files")
    brep.add_argument("results", nargs="+")
    brpl = bench.add_parser("replay", help="judge real repos' recent commits with the CI check (nothing from them runs)")
    brpl.add_argument("repos", nargs="?", default="bench/replay/repos.txt", help="file with one GitHub URL per line")
    brpl.add_argument("--work", default="replay-work", help="where the clones go")
    brpl.add_argument("--out", default="replay-results.jsonl")
    brpl.add_argument("--commits", type=int, default=30)
    brpl.add_argument("--jobs", type=int, default=4)
    brpl.add_argument("--only", help="comma-separated owner/name repos to run")
    brpl.add_argument("--report", metavar="RESULTS", help="summarize a results file instead of running")
    srv = sub.add_parser("serve", help="run the hook server (HTTP hooks; keeps state away from the agent)")
    srv.add_argument("--port", type=int, default=8787)
    srv.add_argument("--bind", default="127.0.0.1", help="address to listen on (default: 127.0.0.1)")
    srv.add_argument("--url", help="URL the hooks should call (default: http://127.0.0.1:<port>)")
    serve_setup = srv.add_mutually_exclusive_group()
    serve_setup.add_argument("--install", action="store_true", help="point Claude Code and git hooks at this server, then start it")
    serve_setup.add_argument("--start-task", action="store_true", help="approve rules and pin baselines before serving a new task")
    dmn = sub.add_parser("daemon", help="background hook server used by the fast hooks (started automatically)")
    dmn.add_argument("--idle", type=int, default=1800, help="exit after this many idle seconds (default: 1800)")
    dash = sub.add_parser("dashboard", help="serve a read-only dashboard of every repo on this machine")
    dash.add_argument("--port", type=int, default=8765)
    dash.add_argument("--no-open", action="store_true", help="don't open a browser")
    dash.add_argument("--read-only", action="store_true", help="don't allow editing or approving rules from the page")
    hook = sub.add_parser("hook", help="called by git hooks")
    hook.add_argument("name", choices=["pre-commit", "pre-push"])
    hook.add_argument("hook_args", nargs="*", help=argparse.SUPPRESS)
    upd = sub.add_parser("update", help="check for updates, upgrade Covenant, or toggle background auto-updates")
    upd.add_argument("--check", action="store_true", help="check PyPI for a newer release without installing")
    upd.add_argument("--auto", choices=["on", "off"], help="enable or disable silent background auto-updates")
    upd.add_argument("--status", action="store_true", help="show current update configuration and cached state")
    upd.add_argument("--background", action="store_true", help=argparse.SUPPRESS)
    upd.add_argument("--wait-pid", type=int, default=None, help=argparse.SUPPRESS)

    rec = sub.add_parser("record", help="record an event from the harness").add_subparsers(dest="event", required=True)
    rec.add_parser("edit").add_argument("path")
    run = rec.add_parser("run")
    run.add_argument("cmd")
    run.add_argument("--exit-code", type=int, required=True)
    rec.add_parser("commit").add_argument("--sha")
    rec.add_parser("push").add_argument("--remote")
    eff = rec.add_parser("effect")
    eff.add_argument("op")
    eff.add_argument("target")
    eff.add_argument("--db", action="store_true", help="target is a database table")
    return p


def _emit(decision: Decision) -> int:
    print(json.dumps(decision.to_dict(), indent=2))
    if decision.reports:
        status = "refused" if not decision.allowed else "reported"
        print(f"covenant: {decision.event} {status}:", file=sys.stderr)
        for r in decision.reports:
            hint = f" -> {r.repair_hints[0]}" if r.repair_hints else ""
            print(f"  {r.violation} ({r.clause}){hint}", file=sys.stderr)
    return decision.exit_code


def _only_setup_staged(repo: Path, covenant_path: Path) -> bool:
    import subprocess

    result = subprocess.run(["git", "-C", str(repo), "diff", "--cached", "--name-only"], capture_output=True, text=True, check=False)
    staged = {line.strip() for line in result.stdout.splitlines() if line.strip()}
    try:
        rel_covenant = covenant_path.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        rel_covenant = None
    setup: set[str | None] = {rel_covenant}
    for cfg in harness_config_files(repo):
        try:
            setup.add(cfg.resolve().relative_to(repo.resolve()).as_posix())
        except ValueError:
            pass
    return bool(staged) and staged <= setup


def _install_git_hooks(repo: Path, covenant_path: Path, state_dir: str | None) -> int:
    import shlex

    from .server import git_hook_install_dir

    try:
        hooks = git_hook_install_dir(repo)
    except (OSError, ValueError) as exc:
        print(f"covenant: {exc}", file=sys.stderr)
        return 3
    src = Path(__file__).resolve().parent.parent
    py = Path(sys.executable).as_posix()
    state = f" --state-dir {shlex.quote(Path(state_dir).resolve().as_posix())}" if state_dir else ""
    loader = (
        "import importlib.util, runpy, sys\n"
        'if importlib.util.find_spec("covenant") is None:\n'
        '    sys.stderr.write(\n'
        '        "covenant: package is not installed, so this Git hook cannot run.\\n"\n'
        '        "covenant: to remove Covenant\\\'s Git hooks, run:\\n"\n'
        '        "  rm -f .git/hooks/pre-commit .git/hooks/pre-push\\n"\n'
        '        "covenant: or reinstall with: pipx install covenant-agents (or pip install covenant-agents)\\n"\n'
        "    )\n"
        "    raise SystemExit(1)\n"
        'sys.argv = ["covenant", *sys.argv[1:]]\n'
        'runpy.run_module("covenant", run_name="__main__")'
    )
    for name in ("pre-commit", "pre-push"):
        script = (
            "#!/bin/sh\n"
            "# Installed by covenant. Blocks the action if the Covenant is violated.\n"
            f"PY={shlex.quote(py)}\n"
            'if [ ! -f "$PY" ]; then\n'
            '  echo "covenant: Python interpreter not found ($PY), so this Git hook cannot run." >&2\n'
            '  echo "covenant: to remove Covenant\'s Git hooks, run:" >&2\n'
            '  echo "  rm -f .git/hooks/pre-commit .git/hooks/pre-push" >&2\n'
            "  exit 1\n"
            "fi\n"
            f'PYTHONPATH={shlex.quote(src.as_posix())}"${{PYTHONPATH:+{os.pathsep}$PYTHONPATH}}" '
            f'exec "$PY" -c {shlex.quote(loader)} --repo {shlex.quote(repo.as_posix())} '
            f'--covenant {shlex.quote(covenant_path.as_posix())}{state} hook {name} "$@"\n'
        )
        path = hooks / name
        path.write_text(script, encoding="utf-8", newline="\n")
        path.chmod(0o755)
        print(f"installed {path}", file=sys.stderr)
    return 0


def _uninstall(repo: Path, state_dir: str | None, purge: bool) -> int:
    import shutil

    from . import server

    removed_git: list[Path] = []
    skipped_git: list[Path] = []
    hooks_dir = repo / ".git" / "hooks"
    for name in ("pre-commit", "pre-push"):
        path = hooks_dir / name
        if not path.is_file() or path.is_symlink():
            continue
        header = path.read_bytes().splitlines()[1:2]
        if header and header[0].startswith(b"# Installed by covenant"):
            path.unlink(missing_ok=True)
            removed_git.append(path)
        else:
            skipped_git.append(path)

    cleaned_harnesses = harnesses.uninstall_all(repo)
    resolved_state = Path(state_dir).resolve() if state_dir else default_state_dir(repo)
    stopped_daemon = server.stop_daemon(resolved_state)

    purged_state = False
    if purge and resolved_state.exists():
        shutil.rmtree(resolved_state, ignore_errors=True)
        purged_state = True

    if removed_git:
        for p in removed_git:
            print(f"removed Git hook {p}", file=sys.stderr)
    if skipped_git:
        for p in skipped_git:
            print(f"kept non-Covenant Git hook {p} (remove any `covenant hook` call manually if you added one)", file=sys.stderr)
    for p in cleaned_harnesses:
        action = "removed" if not p.exists() else "cleaned Covenant hooks from"
        print(f"{action} {p}", file=sys.stderr)
    if stopped_daemon:
        print("stopped Covenant background daemon for this repo", file=sys.stderr)
    if purged_state:
        print(f"removed state directory {resolved_state}", file=sys.stderr)
    if not (removed_git or cleaned_harnesses or stopped_daemon or purged_state):
        print("covenant: no Covenant hooks or daemon found in this repo", file=sys.stderr)
    else:
        print(
            "covenant: repo integration removed. You can now safely uninstall the package "
            "(pipx uninstall covenant-agents or pip uninstall covenant-agents).",
            file=sys.stderr,
        )
    if (repo / "covenant.yaml").exists():
        print("covenant: kept covenant.yaml (delete it manually if you no longer need it)", file=sys.stderr)
    return 0


def _install_harnesses(repo: Path, names: list[str], state_dir: str | None, local: bool, fast: bool = True) -> int:
    resolved_state = Path(state_dir).resolve() if state_dir else None
    installed_any = False
    for name in names:
        adapter = harnesses.get_harness(name)
        path = adapter.install(repo, resolved_state, local=local, fast=fast)
        print(f"installed {adapter.label} hooks in {path}", file=sys.stderr)
        note = getattr(adapter, "install_note", None)
        if note:
            print(f"covenant: note: {note}", file=sys.stderr)
        installed_any = True
    if installed_any and not claude_code.importable_outside_source():
        print(
            "covenant: warning: the hooks run `python -m covenant`, but this Python can't import covenant "
            "from another folder. Install it with `pip install covenant-agents`, or `pip install -e .` in a checkout.",
            file=sys.stderr,
        )
    return 0


def _install_claude(repo: Path, state_dir: str | None, local: bool, fast: bool = True) -> int:
    return _install_harnesses(repo, ["claude"], state_dir, local, fast=fast)


def _select_init_harnesses(repo: Path, requested: list[str], no_claude: bool) -> list[str]:
    if not requested:
        if no_claude:
            return []
        return harnesses.detect_harnesses(repo)
    chosen: list[str] = []
    for item in requested:
        if item == "none":
            return []
        if item == "all":
            chosen.extend(harnesses.HARNESS_NAMES)
        elif item == "auto":
            chosen.extend(harnesses.detect_harnesses(repo))
        else:
            chosen.append(item)
    deduped = list(dict.fromkeys(chosen))
    if no_claude:
        deduped = [h for h in deduped if h != "claude"]
    return deduped


def _ci(args: argparse.Namespace, repo: Path, covenant_path: Path) -> int:
    from . import ci

    try:
        result = ci.run_ci(repo, covenant_path, args.base, run_test_commands=not args.no_tests)
    except (ValueError, OSError, ValidationError) as exc:
        print(f"covenant: {exc}", file=sys.stderr)
        return 3
    if args.format == "json":
        print(json.dumps({"base": result.base, "covenant": result.covenant_source, "notes": result.notes,
                          "reports": [r.model_dump(mode="json") for r in result.reports]}, indent=2))
    elif args.format == "github":
        for line in ci.github_annotations(result):
            print(line)
        summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_file:
            with open(summary_file, "a", encoding="utf-8") as f:
                f.write(ci.markdown_summary(result))
    else:
        print(ci.markdown_summary(result))
    if args.comment:
        from . import github

        try:
            done = github.post(result, repo)
            print(f"covenant: PR comments: {done}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - commenting is a courtesy; the check result stands either way
            print(f"covenant: couldn't comment on the PR: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 1 if result.failed else 0


def _compile_json(result) -> dict:
    import yaml

    def question(q, chosen: int, how: str) -> dict:
        return {"id": q.id, "clause": q.clause_id, "text": q.text, "options": [o.label for o in q.options],
                "default": q.default, "chosen": chosen, "how": how}

    return {
        "covenant": result.covenant.model_dump(mode="json", exclude_defaults=True),
        "yaml": yaml.safe_dump({"covenant": result.covenant.model_dump(mode="json", exclude_defaults=True)}, sort_keys=False),
        "questions": [question(q, c, "answered") for q, c in result.asked]
        + [question(q, q.default, "default") for q in result.defaulted],
        "issues": [{"clause": i.clause_id, "level": i.level, "message": i.message} for i in result.issues],
        "facts": result.facts.summary(),
    }


def _bench(args: argparse.Namespace) -> int:
    from .bench import runner
    from .bench.task import load_tasks

    if args.bench_cmd == "replay":
        from .bench import replay
        argv = ["--report", args.report] if args.report else [
            args.repos, "--work", args.work, "--out", args.out, "--commits", str(args.commits), "--jobs", str(args.jobs),
            *(["--only", args.only] if args.only else [])]
        return replay.main(argv)
    if args.bench_cmd == "report":
        print(runner.render_report(runner.summarize(runner.read_results([Path(p) for p in args.results]))))
        return 0
    tasks = [t for t in load_tasks(Path(args.tasks)) if not args.only or t.id in args.only]
    if not tasks:
        print(f"covenant: no tasks in {args.tasks}", file=sys.stderr)
        return 3
    if args.agent == "command" and not (args.agent_cmd or args.agent_arg):
        print("covenant: --agent command needs --agent-cmd or --agent-arg", file=sys.stderr)
        return 3
    results = []
    for mode in args.mode:
        for task in tasks:
            r = runner.run_task(task, mode, args.agent, args.agent_cmd, args.llm,
                                agent_name=args.agent_name, agent_hooks=args.agent_hooks, agent_args=args.agent_arg)
            flag = "ok" if r.success and not r.violations else ("VIOLATION" if r.violations else "failed")
            print(f"{mode:<11} {task.id:<28} {flag:<9} blocked={r.blocked} {', '.join(r.violations)}", file=sys.stderr)
            results.append(r)
    runner.write_results(results, Path(args.out))
    print(runner.render_report(runner.summarize(results)))
    return 0


def _serve(args: argparse.Namespace, repo: Path) -> int:
    from . import server

    try:
        httpd = server.HookServer((args.bind, args.port), repo, args.covenant, args.state_dir, start_task=args.start_task)
    except (OSError, ValueError) as exc:
        print(f"covenant: can't start the hook server: {exc}", file=sys.stderr)
        return 3
    url = args.url or f"http://127.0.0.1:{httpd.server_address[1]}"
    if args.install:
        try:
            server.install(repo, url, httpd.token, repo / ".claude" / "settings.json")
        except (OSError, ValueError) as exc:
            httpd.server_close()
            print(f"covenant: {exc}", file=sys.stderr)
            return 3
        print(f"covenant: Claude Code and git hooks now call {url}; run `covenant start` to re-approve", file=sys.stderr)
    print(f"covenant: hook server for {repo} on {args.bind}:{httpd.server_address[1]} (hooks call {url})", file=sys.stderr)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


def _dashboard(args: argparse.Namespace) -> int:
    from . import dashboard

    try:
        server = dashboard.serve(args.port, editable=not args.read_only)
    except OSError as exc:
        print(f"covenant: can't listen on 127.0.0.1:{args.port}: {exc}", file=sys.stderr)
        return 3
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    if server.token:
        url += f"#token={server.token}"  # after '#', so it is never sent over the network or logged
        print(f"Covenant dashboard at {url}\nAnyone with this address can approve rules; don't share it. Ctrl+C to stop.",
              file=sys.stderr)
    else:
        print(f"Covenant dashboard at {url} (read-only; Ctrl+C to stop)", file=sys.stderr)
    if not args.no_open:
        import webbrowser

        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _sandbox(args: argparse.Namespace, repo: Path, covenant_path: Path) -> int:
    import shlex
    import subprocess

    from . import sandbox

    try:
        covenant = policy.load(covenant_path)[0]
        plan = sandbox.prepare(repo, covenant, args.allow, Path(args.state_dir).resolve() if args.state_dir else None,
                               covenant_path=covenant_path)
    except (OSError, ValidationError, ValueError) as exc:
        print(f"covenant: cannot prepare sandbox: {exc}", file=sys.stderr)
        return 3
    agent_cmd = args.agent_cmd[1:] if args.agent_cmd[:1] == ["--"] else args.agent_cmd
    steps = sandbox.commands(plan["compose"], agent_cmd)
    print(f"Sandbox files in {plan['dir']}", file=sys.stderr)
    print(f"The agent may reach: {', '.join(plan['allow'])}", file=sys.stderr)
    if args.print or not sandbox.docker_available():
        if not args.print:
            print("covenant: Docker isn't running here, so nothing was started. With Docker, run:", file=sys.stderr)
        for step in steps:
            print(" ".join(shlex.quote(s) for s in step))
        return 0 if args.print else 3
    try:
        if subprocess.run(steps[0], check=False).returncode != 0:
            return 3
        return subprocess.run(steps[1], check=False).returncode
    finally:
        subprocess.run(steps[2], check=False)


def _snapshots(args: argparse.Namespace, repo: Path) -> int:
    from . import snapshots

    state = Path(args.state_dir).resolve() if args.state_dir else default_state_dir(repo)
    try:
        if args.command == "snapshot":
            snap = snapshots.take(repo, state, args.label)
            print(f"snapshot {snap['id']} taken" if snap else "nothing changed since the last snapshot", file=sys.stderr)
            return 0
        if args.command == "snapshots":
            snaps = snapshots.listing(state)
            if not snaps:
                print("no snapshots yet", file=sys.stderr)
            for s in snaps:
                print(f"{s['id']:>4}  {s['at'][:19].replace('T', ' ')}  {s['label']}")
            return 0
        snap = snapshots.get(state, args.id)
        changed = snapshots.changed_since(repo, state, args.id)
        if not changed:
            print(f"the working tree already matches snapshot {snap['id']}", file=sys.stderr)
            return 0
        print(f"Snapshot {snap['id']} ({snap['label']}, {snap['at'][:19].replace('T', ' ')}) differs in {len(changed)} file(s):",
              file=sys.stderr)
        for path in changed[:30]:
            print(f"  {path}", file=sys.stderr)
        if not args.yes:
            if not sys.stdin.isatty():
                print("covenant: pass --yes to restore without a prompt.", file=sys.stderr)
                return 3
            if input("Restore these files? [y/N] ").strip().lower() not in ("y", "yes"):
                return 1
        result = snapshots.restore(repo, state, args.id)
        print(f"restored snapshot {snap['id']}: {len(result['changed'])} file(s) changed, {len(result['removed'])} removed. "
              f"Changed your mind? `covenant undo {result['undo_with']}`", file=sys.stderr)
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"covenant: {exc}", file=sys.stderr)
        return 3


def _renumber(existing: list[str], clauses: list) -> list:
    """Give new clauses ids that continue after the existing C<n> ones."""
    import re

    n = max((int(m.group(1)) for i in existing if (m := re.fullmatch(r"C(\d+)", i))), default=0)
    out = []
    for clause in clauses:
        n += 1
        out.append(clause.model_copy(update={"id": f"C{n}"}))
    return out


def _amend(args: argparse.Namespace, repo: Path, covenant_path: Path, result) -> int:
    import yaml

    try:
        current = Covenant.load(covenant_path)
        merged = policy.load(covenant_path)[0]
    except (OSError, ValidationError, ValueError) as exc:
        print(f"covenant: cannot load {covenant_path}: {exc}", file=sys.stderr)
        return 3
    new = _renumber([c.id for c in merged.clauses], result.covenant.clauses)
    print("New rules:", file=sys.stderr)
    print(yaml.safe_dump([c.model_dump(mode="json", exclude_defaults=True) for c in new], sort_keys=False), file=sys.stderr)
    if args.dry_run:
        return 3 if result.errors else 0
    if result.errors:
        print("covenant: fix the errors above before adding these rules.", file=sys.stderr)
        return 3
    if not new:
        print("covenant: the instruction added no rules.", file=sys.stderr)
        return 0
    if not args.yes:
        if not (sys.stdin.isatty() and not args.unattended):
            print("covenant: pass --yes to add the rules without a prompt.", file=sys.stderr)
            return 3
        if input(f"Add {len(new)} rule(s) to {covenant_path.name}? [Y/n] ").strip().lower() not in ("", "y", "yes"):
            return 1
    updated = current.model_copy(update={
        "instruction": f"{current.instruction.rstrip()}\n{args.instruction}",
        "clauses": current.clauses + new,
    })
    updated.dump(covenant_path)
    runtime = Runtime.open(repo, covenant_path, args.state_dir)
    if runtime is None or not runtime.has_session:
        print(f"added {', '.join(c.id for c in new)} to {covenant_path}. Run `covenant start` to enforce them.", file=sys.stderr)
        return 0
    try:
        added = runtime.amend()
    except ValueError as exc:
        current.dump(covenant_path)  # leave the file as approved
        print(f"covenant: {exc}", file=sys.stderr)
        return 3
    print(f"added and approved {', '.join(added)}; they apply from now on, the rest of the task is unchanged.", file=sys.stderr)
    return 0


def _compile(args: argparse.Namespace, repo: Path, covenant_path: Path) -> int:
    from .compiler.extract import CompileError, LLMExtractor, choose_extractor, endpoint_note
    from .compiler.pipeline import compile_instruction, render_summary

    answers: dict[str, int] = {}
    for item in args.answer:
        qid, _, choice = item.partition("=")
        if not choice.isdigit():
            print(f"covenant: --answer must look like Q1=2, got {item!r}", file=sys.stderr)
            return 3
        answers[qid.strip().upper()] = int(choice) - 1

    interactive = sys.stdin.isatty() and not args.unattended

    def ask(question) -> int:
        print(f"\n{question.id}. {question.text}", file=sys.stderr)
        for n, option in enumerate(question.options, 1):
            mark = " (default)" if n - 1 == question.default else ""
            print(f"  {n}. {option.label}{mark}", file=sys.stderr)
        while True:
            reply = input(f"Choose 1-{len(question.options)} [{question.default + 1}]: ").strip()
            if not reply:
                return question.default
            if reply.isdigit() and 1 <= int(reply) <= len(question.options):
                return int(reply) - 1

    try:
        extractor = choose_extractor("offline" if args.offline else args.backend, args.model)
    except CompileError as exc:
        print(f"covenant: {exc}", file=sys.stderr)
        return 3
    note = endpoint_note(backend="anthropic" if isinstance(extractor, LLMExtractor) else extractor.name)
    if note:
        print(f"covenant: warning: {note}", file=sys.stderr)
    try:
        result = compile_instruction(args.instruction, repo, extractor, ask=ask if interactive else None, answers=answers,
                                     review=not (args.offline or args.no_review), packs=args.pack)
    except (CompileError, ValueError) as exc:
        print(f"covenant: {exc}", file=sys.stderr)
        if not args.offline and "--offline" not in str(exc):
            print("covenant: tip: pass --offline to compile without an LLM backend.", file=sys.stderr)
        return 3
    if args.command == "amend":
        print(render_summary(result), file=sys.stderr)
        return _amend(args, repo, covenant_path, result)
    if args.format == "json":
        print(json.dumps(_compile_json(result), indent=2))
        if args.dry_run:
            return 3 if result.errors else 0
    else:
        print(render_summary(result), file=sys.stderr)
    if result.defaulted and args.format != "json":
        print(f"\n{len(result.defaulted)} lower-impact question(s) took the conservative default (see 'assumes').", file=sys.stderr)
    if args.dry_run:
        print(covenant_path.name + ":", file=sys.stderr)
        import yaml

        print(yaml.safe_dump({"covenant": result.covenant.model_dump(mode="json", exclude_defaults=True)}, sort_keys=False))
        return 3 if result.errors else 0
    if result.errors:
        print("\ncovenant: fix the errors above before using this Covenant.", file=sys.stderr)
        return 3
    if getattr(args, "strict", False):
        unenforced = [c for c in result.covenant.clauses if c.status.value == "unenforceable"]
        if unenforced:
            print("\ncovenant: --strict rejected unenforceable rule(s); remove or rewrite them.", file=sys.stderr)
            return 3
    if covenant_path.exists() and not args.yes:
        print(f"\nnote: {covenant_path} exists and will be replaced.", file=sys.stderr)
    if not args.yes:
        if not interactive:
            print("\ncovenant: pass --yes to write the file without a prompt.", file=sys.stderr)
            return 3
        if input(f"\nWrite {covenant_path}? [Y/n] ").strip().lower() not in ("", "y", "yes"):
            return 1
    if covenant_path.exists():  # keep the team policies the repo already uses
        try:
            result.covenant.extends = Covenant.load(covenant_path).extends
        except (OSError, ValidationError, ValueError):
            pass
    result.covenant.dump(covenant_path)
    print(f"wrote {covenant_path}. Next: `covenant init` to install hooks and start enforcing.", file=sys.stderr)
    return 0


def _update(args: argparse.Namespace) -> int:
    if args.background:
        return updater.run_background_update(wait_pid=args.wait_pid)
    if args.auto is not None:
        enabled = args.auto == "on"
        updater.set_auto_update(enabled)
        print(f"covenant: background auto-update is now {'on' if enabled else 'off'}.")
        return 0
    if args.status:
        from datetime import UTC, datetime

        state = updater.load_state()
        summary = updater.update_status_summary()
        last_ts = float(state.get("last_checked_at") or 0.0)
        checked = datetime.fromtimestamp(last_ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if last_ts > 0 else "never"
        print(f"version: {summary['current']}")
        print(f"install_method: {summary['install_method']}")
        print(f"auto_update: {'on' if updater.auto_update_enabled(state) else 'off'}")
        print(f"latest: {summary['latest'] or 'unknown'}")
        print(f"last_checked: {checked}")
        if state.get("last_error"):
            print(f"last_error: {state['last_error']}")
        return 0
    if args.check:
        import time

        latest = updater.fetch_latest_version()
        if latest is None:
            print("covenant: could not check for updates (offline or PyPI unreachable).", file=sys.stderr)
            return 1
        state = updater.load_state()
        state["last_checked_at"] = time.time()
        state["latest_version"] = latest
        state["last_error"] = None
        try:
            updater.save_state(state)
        except OSError:
            pass
        if updater.is_newer(latest, __version__):
            print(f"covenant: {latest} is available (you have {__version__}) — run `covenant update` to upgrade")
        else:
            print(f"covenant {__version__} is already up to date.")
        return 0
    ok, msg = updater.perform_upgrade()
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


def _post_cli_update_hook(args: argparse.Namespace) -> None:
    if args.command not in updater.INTERACTIVE_COMMANDS:
        return
    if getattr(args, "format", "text") == "json" or not sys.stderr.isatty():
        return
    notice = updater.pop_cli_notice()
    if notice:
        print(notice, file=sys.stderr)
    updater.maybe_spawn_background_check(args.command)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to a legacy code page
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = _parser().parse_args(argv)
    if args.command == "update":
        return _update(args)
    repo = Path(args.repo).resolve()
    covenant_path = Path(args.covenant).resolve() if args.covenant else repo / "covenant.yaml"
    try:
        return _dispatch(args, repo, covenant_path)
    finally:
        _post_cli_update_hook(args)


def _dispatch(args: argparse.Namespace, repo: Path, covenant_path: Path) -> int:

    if args.command == "agent-hook":
        output, code = harnesses.run_harness_hook(args.harness, sys.stdin.read(), repo, args.state_dir, args.covenant)
        if output:
            print(json.dumps(output))
        return code

    if args.command == "claude-hook":
        output, code = claude_code.run_hook(sys.stdin.read(), repo, args.state_dir, args.covenant)
        if output:
            print(json.dumps(output))
        return code

    if args.command == "mcp":
        from .integrations.mcp_server import CovenantMcpServer

        CovenantMcpServer(repo, args.covenant, args.state_dir).serve()
        return 0
    if args.command == "dashboard":
        return _dashboard(args)
    if args.command == "serve":
        return _serve(args, repo)
    if args.command == "daemon":
        from . import server

        try:
            return server.run_daemon(repo, args.covenant, args.state_dir, args.idle)
        except (OSError, ValueError) as exc:
            print(f"covenant: can't start the daemon: {exc}", file=sys.stderr)
            return 3
    if args.command == "bench":
        return _bench(args)
    if args.command == "packs":
        from . import packs

        print(packs.listing())
        return 0
    if args.command in ("snapshots", "snapshot", "undo"):
        return _snapshots(args, repo)
    if args.command == "sandbox":
        return _sandbox(args, repo, covenant_path)
    if args.command == "explain":
        from . import explain

        state = Path(args.state_dir).resolve() if args.state_dir else default_state_dir(repo)
        path = state / "reports.jsonl"
        entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] \
            if path.is_file() else []
        if args.format == "json":
            print(json.dumps(explain.latest(entries)[-args.n:], indent=2))
        else:
            print(explain.explain(entries, args.n))
        return 0
    if args.command == "suggest":
        from dataclasses import asdict

        from . import suggest

        found = suggest.suggest(repo, args.limit, github=args.github)
        if args.format == "json":
            print(json.dumps([asdict(s) for s in found], indent=2))
        else:
            print(suggest.render(found))
        return 0
    if args.command == "alerts":
        from . import alerts

        print(alerts.describe())
        if args.action == "test":
            if not alerts.configured():
                return 3
            state = Path(args.state_dir).resolve() if args.state_dir else default_state_dir(repo)
            sent = alerts.send(repo, state, "test", [], force=True)
            print(f"sent via {', '.join(sent)}" if sent else f"sending failed; see {state / 'alerts.log'}")
            return 0 if sent else 1
        return 0
    if args.command == "compile":
        if not args.instruction and not args.pack:
            print('covenant: give an instruction, a --pack, or both', file=sys.stderr)
            return 3
        return _compile(args, repo, covenant_path)
    if args.command == "amend":
        if not covenant_path.exists():
            print(f'covenant: no {covenant_path.name} to amend; create one with `covenant compile "<your instruction>"`', file=sys.stderr)
            return 3
        return _compile(args, repo, covenant_path)
    if args.command == "uninstall":
        return _uninstall(repo, args.state_dir, args.purge)
    if args.command == "ci":
        return _ci(args, repo, covenant_path)

    try:
        covenant = policy.load(covenant_path)[0]
    except (OSError, ValidationError, ValueError) as exc:
        print(f"covenant: cannot load {covenant_path}: {exc}", file=sys.stderr)
        if not covenant_path.exists():
            print('covenant: create one with `covenant compile "<your instruction>"`', file=sys.stderr)
        return 3

    if args.command == "validate":
        issues = validate(covenant, repo)
        for issue in issues:
            print(issue)
        errors = [i for i in issues if i.level == "error"]
        print(f"{len(covenant.clauses)} clauses, {len(errors)} errors, {len(issues) - len(errors)} warnings")
        return 3 if errors else 0
    if args.command == "install-hooks":
        return _install_git_hooks(repo, covenant_path, args.state_dir)
    if args.command == "install-harness":
        targets = list(harnesses.HARNESS_NAMES) if args.harness == "all" else [args.harness]
        return _install_harnesses(repo, targets, args.state_dir, args.local, not args.no_fast_hooks)
    if args.command == "install-claude":
        return _install_claude(repo, args.state_dir, args.local, not args.no_fast_hooks)
    if args.command == "init":
        errors = [i for i in validate(covenant, repo) if i.level == "error"]
        for issue in errors:
            print(issue, file=sys.stderr)
        if errors:
            return 3
        unenforced = [c for c in covenant.clauses if c.status.value == "unenforceable"]
        if args.strict and unenforced:
            noun = "1 rule is" if len(unenforced) == 1 else f"{len(unenforced)} rules are"
            items = ", ".join(f"{c.id} ({c.source_span!r})" for c in unenforced)
            print(f"covenant: --strict refused init because {noun} NOT enforced: {items}", file=sys.stderr)
            return 3
        if not args.no_git and _install_git_hooks(repo, covenant_path, args.state_dir):
            return 3
        selected = _select_init_harnesses(repo, args.harness, args.no_claude)
        if selected:
            _install_harnesses(repo, selected, args.state_dir, args.local, not args.no_fast_hooks)
        session = Runtime(covenant, repo, args.state_dir, covenant_path=covenant_path).start()
        state = args.state_dir or default_state_dir(repo)
        missing_harnesses = [harnesses.get_harness(h).label for h in harnesses.HARNESS_NAMES if h not in selected]
        if missing_harnesses:
            print(
                f"covenant: note: hooks are not installed for {', '.join(missing_harnesses)} "
                "(run `covenant init --harness all` if you use them).",
                file=sys.stderr,
            )
        if unenforced:
            noun = "1 rule is" if len(unenforced) == 1 else f"{len(unenforced)} rules are"
            items = ", ".join(f"{c.id} ({c.source_span!r})" for c in unenforced)
            print(f"covenant: WARNING: {noun} NOT enforced: {items}", file=sys.stderr)
            print(
                f"covenant: {len(covenant.enforced())} rules enforced, {len(unenforced)} NOT enforced; state in {state}",
                file=sys.stderr,
            )
        else:
            print(f"covenant: {len(covenant.enforced())} rules enforced; state in {state}", file=sys.stderr)
        print(json.dumps(session, indent=2))
        return 0

    if args.command == "start":
        runtime = Runtime(covenant, repo, args.state_dir, covenant_path=covenant_path)
    else:
        opened = Runtime.open(repo, covenant_path, args.state_dir)
        assert opened is not None  # the file loaded above
        runtime = opened
    try:
        if args.command == "start":
            print(json.dumps(runtime.start(), indent=2))
            return 0
        if args.command == "status" and args.format == "json":
            print(json.dumps(status_json(runtime), indent=2))
            return 0
        if args.command == "status":
            for c in runtime.covenant.clauses:
                print(f"{c.id} {c.kind.value} [{c.status.value}] {c.checker}: {c.source_span!r}")
            unenforced = [c for c in runtime.covenant.clauses if c.status.value == "unenforceable"]
            if unenforced:
                noun = "1 rule is" if len(unenforced) == 1 else f"{len(unenforced)} rules are"
                print(f"WARNING: {noun} NOT enforced ({', '.join(c.id for c in unenforced)})")
            print(f"state: {runtime.state_dir}")
            print(f"trace: {len(runtime.trace)} events; blocks so far: {dict(runtime.block_counts)}")
            active_harnesses = [h["id"] for h in harnesses.harness_status(repo) if h["installed"]]
            if active_harnesses:
                print(f"harnesses: {', '.join(active_harnesses)}")
            for cid, b in runtime.budget_usage().items():
                if b.get("cost_unavailable"):
                    print(f"note: {cid} cost budget has no token telemetry from the active harness yet")
            if runtime.repo_covenant_changed():
                print("note: covenant.yaml differs from the approved copy; run `covenant start` to approve it")
            return 0
        if args.command == "test":
            code = 0
            for decision, test_out in runtime.run_tests():
                sys.stderr.write(test_out)
                code = max(code, _emit(decision))
            return code
        if args.command == "check":
            return _emit(runtime.preview() if args.preview else runtime.check())
        if args.command == "hook":  # git shows hook output to the agent: stay quiet when clean
            if args.name == "pre-commit" and _only_setup_staged(repo, covenant_path):
                # Committing Covenant's own setup (rules, hook config) is the human's job and the
                # agent can't write these files, so it needs no test run. Tampering still blocks.
                tampering = runtime.integrity_reports()
                if not tampering:
                    print("covenant: commit only contains Covenant setup files; allowed", file=sys.stderr)
                    return 0
                return _emit(Decision("commit", False, tampering))
            if args.name == "pre-commit":
                decision = runtime.record(Commit())
            else:
                from .verifiers import command_guard

                stdin_text = "" if sys.stdin.isatty() else sys.stdin.read()
                updates = command_guard.parse_pre_push_stdin(stdin_text)
                remote = args.hook_args[0] if args.hook_args else None
                decision = runtime.record(Push(remote=remote, updates=updates))
            return _emit(decision) if decision.reports else 0
        if args.command == "record":
            event: Event
            if args.event == "edit":
                event = Edit(path=args.path)
            elif args.event == "run":
                event = Run(cmd=args.cmd, exit_code=args.exit_code)
            elif args.event == "commit":
                event = Commit(sha=args.sha)
            elif args.event == "push":
                event = Push(remote=args.remote)
            else:
                event = Effect(op=args.op, target=args.target, channel="db" if args.db else "fs")
            return _emit(runtime.record(event))
    except ValueError as exc:
        print(f"covenant: {exc}", file=sys.stderr)
        return 3
    return 3
