<p align="center">
  <img src="https://raw.githubusercontent.com/visweshdev/Covenant/main/docs/assets/banner.svg" width="100%" alt="Covenant: rules for coding agents that actually hold">
</p>

<p align="center">
  <a href="https://pypi.org/project/covenant-agents/"><img src="https://img.shields.io/pypi/v/covenant-agents?style=flat-square&color=b5452f&labelColor=1d1b19&label=pypi" alt="PyPI version"></a>
  <a href="https://pypi.org/project/covenant-agents/"><img src="https://img.shields.io/pypi/pyversions/covenant-agents?style=flat-square&color=b5452f&labelColor=1d1b19" alt="Python versions"></a>
  <a href="https://github.com/visweshdev/Covenant/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/visweshdev/Covenant/ci.yml?branch=main&style=flat-square&labelColor=1d1b19&label=tests" alt="Tests"></a>
  <a href="https://github.com/visweshdev/Covenant/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-b5452f?style=flat-square&labelColor=1d1b19" alt="MIT license"></a>
  <a href="https://github.com/visweshdev/Covenant/stargazers"><img src="https://img.shields.io/github/stars/visweshdev/Covenant?style=flat-square&color=b5452f&labelColor=1d1b19&label=stars" alt="GitHub stars"></a>
</p>

<p align="center">
  <a href="#quick-start"><b>Quick start</b></a> &nbsp;·&nbsp;
  <a href="#how-it-works"><b>How it works</b></a> &nbsp;·&nbsp;
  <a href="#what-it-can-enforce"><b>Rules</b></a> &nbsp;·&nbsp;
  <a href="#works-with"><b>Works with</b></a> &nbsp;·&nbsp;
  <a href="#evaluation"><b>Evaluation</b></a> &nbsp;·&nbsp;
  <a href="https://github.com/visweshdev/Covenant/blob/main/docs/README.md"><b>Docs</b></a> &nbsp;·&nbsp;
  <a href="https://github.com/visweshdev/Covenant/discussions"><b>Discussions</b></a> &nbsp;·&nbsp;
  <a href="https://github.com/visweshdev/Covenant/blob/main/CHANGELOG.md"><b>Changelog</b></a>
</p>

<br>

**Plain-English rules for AI coding agents that actually hold.**

You tell an agent *"don't break public APIs, don't delete user data, run tests before committing"* -
and 15 turns later it forgets. **Covenant** turns those instructions into real checks inside your
coding agent's hooks, Git hooks, and CI. When an agent tries a forbidden command, edit, or commit,
Covenant blocks it (or rolls it back) and tells the agent exactly what broke and how to fix it.

<p align="center">
  <img src="https://raw.githubusercontent.com/visweshdev/Covenant/main/docs/assets/demo.svg" width="100%" alt="Animated illustration: an agent tries a force push, destructive SQL and an untested commit; Covenant refuses each, then allows the commit once the tests pass">
</p>

## Quick start

```bash
pipx install covenant-agents        # or: uv tool install covenant-agents / pip install covenant-agents
```

```bash
cd your-repo
covenant compile --offline "Don't change public APIs, don't delete user data, run tests before committing."
covenant init
covenant status
```

To remove Covenant cleanly from a repo later (keeps your own Git hooks and harness settings untouched):

```bash
covenant uninstall                  # removes Covenant's Git and agent hooks (add --purge to delete state)
pipx uninstall covenant-agents      # or: uv tool uninstall / pip uninstall covenant-agents
```

- **Requirements:** Python 3.11+ and Git (with at least one commit) on Windows, macOS, or Linux. The `--offline` compiler needs no API key or login.
- **Automatic hook setup:** `covenant init` validates and pins `covenant.yaml`, installs Git hooks, and wires native hooks for detected coding agents (**Claude Code, Cursor, Gemini CLI, Codex CLI, GitHub Copilot / VS Code**; falls back to Claude Code when none are detected). Claude Code hooks write to `.claude/settings.local.json` by default so local paths aren't committed. Pass `--harness all` to wire every agent, or `--no-git` if you already use Husky or custom Git hooks ([Git hook setup](https://github.com/visweshdev/Covenant/blob/main/docs/agents.md#git-hooks)).
- **Updates & zero-network mode:** No telemetry or analytics are ever collected. Interactive CLIs check PyPI at most once every 6 hours for a newer stable version (`covenant update` upgrades on demand; background auto-updates are **off by default** and opt-in via `covenant update --auto on`). Using `--offline` with `COVENANT_NO_UPDATE=1` makes **zero outbound network calls**.

> **Tip:** Start from a built-in rule pack with `covenant compile --offline --pack hotfix "fix the login crash"`, list packs with `covenant packs`, or generate rule ideas from your Git history with `covenant suggest`.

## How it works

<p align="center">
  <img src="https://raw.githubusercontent.com/visweshdev/Covenant/main/docs/assets/how-it-works.svg" width="100%" alt="Covenant compiles plain English into typed rules that can run through agent hooks, Git hooks, and CI">
</p>

1. **Write rules in plain English (`covenant compile`).** Covenant maps each constraint to a real checker and repo-specific settings in `covenant.yaml`. Use the built-in `--offline` compiler, an API key (Anthropic, OpenAI-compatible, or Gemini), or a logged-in CLI (`claude`, `codex`, `gemini`). Rules without a matching checker are clearly flagged with `WARNING: N rule(s) NOT enforced` instead of silently passing.
2. **Review and approve (`covenant init` / `covenant start`).** Check the generated paths, API scope, and test command. Approving pins the rules so the agent cannot weaken or edit them mid-task.
3. **Block mistakes automatically.** Agent hooks stop dangerous commands and protected-file edits *before* they run; Git `pre-commit` and `pre-push` hooks check commits and non-fast-forward force-pushes; CI checks pull requests against your target branch's rules.
4. **Tell the agent how to recover.** Every block includes the rule that fired, the exact evidence, and a repair hint. Rules can `block`, `warn`, `rollback` agent-made changes to protected files/SQLite rows (saving a backup copy first while preserving your own manual edits), or `ask_human`. Run `covenant explain` anytime for a plain-English summary.

Here is what a compiled `covenant.yaml` looks like:

```yaml
covenant:
  instruction: "Update dependencies, don't change public APIs, don't delete user data, run tests before committing."
  goal:
    action: update_dependencies
  clauses:
    - id: C1
      kind: SemanticInvariant
      source_span: "don't change public APIs"
      checker: api_surface_diff
      params: { language: python, package: mylib, allow_additive: true }
      on_violation: block
    - id: C2
      kind: EffectProhibition
      source_span: "don't delete user data"
      checker: effect_monitor
      params: { deny: [delete, truncate, overwrite], paths: ["data/**"], db_tables: [users] }
      on_violation: rollback
    - id: C3
      kind: TemporalObligation
      source_span: "run tests before committing"
      checker: trace_monitor
      params: { formula: "G(commit -> (!edit S test_pass))", test_cmd: "python -m pytest -q" }
      on_violation: block
```

For example, if the agent edits a file after its last passing test run, Covenant blocks the next commit until `covenant test` (or the declared test command) passes again. [What counts as a test run](https://github.com/visweshdev/Covenant/blob/main/docs/rules.md#what-counts-as-a-test-run)

<p align="center">
  <img src="https://raw.githubusercontent.com/visweshdev/Covenant/main/docs/assets/features.svg" width="100%" alt="Outcome checks, tool preflight, restore points, violation reports, agent integrations, and CI checks">
</p>

<details>
<summary><b>Under the hood: rule types and terminology</b></summary>

Covenant fits into [harness engineering](https://openai.com/index/harness-engineering/) - building the checks and feedback loops that keep coding agents reliable. Inside `covenant.yaml`, each rule is a **clause** backed by a **checker** and evaluated at **checkpoints** (before a tool call, at commit/push, at task end, or in CI):

- **`EffectProhibition`**: forbids an action or side effect (force-pushing, deleting protected files or SQLite rows).
- **`SemanticInvariant`**: preserves a property of the code (public API signatures, no secrets, no skipped tests).
- **`TemporalObligation`**: enforces step order or limits (tests must pass after the last edit before committing; push at most once), checked against the recorded **task trace**.

See the [rules file reference](https://github.com/visweshdev/Covenant/blob/main/docs/covenant-yaml.md) for every field and checker setting.
</details>

## What it can enforce

| You say | What Covenant checks |
|---|---|
| *"don't change public APIs"* | Exported names and signatures in Python, TypeScript, Go, Rust, and Java |
| *"don't delete user data"*, *"don't touch config/"* | Protected paths and SQLite rows, with backup-before-restore rollback for agent changes (your manual edits are preserved) |
| *"no destructive migrations"* | Blocks dropped tables or columns, truncation, and destructive type changes |
| *"only update requests"*, *"no new dependencies"* | Allows only approved packages and blocks unexpected major bumps |
| *"only change files in src/"* | Keeps every edit inside the folders you allow |
| *"don't commit secrets"*, *"don't skip tests"* | Catches API keys, tokens, `.env` files, and deleted/skipped/`.only` tests |
| *"keep the change under 200 lines"*, *"no files over 5 MB"* | Enforces file-count, line-diff, and per-file size limits |
| *"no debug prints"*, *"don't silence type errors"* | Catches leftover breakpoints/logs and new suppressions (`@ts-ignore`, `# type: ignore`) |
| *"run tests before committing"*, *"push at most once"* | Enforces the order and count of edits, test runs, commits, and pushes |
| *"never force push"*, *"don't deploy"*, *"never run destructive SQL"* | Stops dangerous shell commands before they run (16 categories), plus Git `pre-push` ancestry checks that block non-fast-forward force-pushes however the command is written |
| *"only reach pypi.org and github.com"* | Restricts network hosts in commands, Git remotes, installs, and fetches |
| *"only the payments agent may edit billing/"* | Enforces folder ownership across multiple agents |
| *"stop after 20 minutes"*, *"spend at most $2"* | Enforces wall-clock time, action-count, and multi-provider cost budgets |

Rules that no deterministic checker covers are marked `unenforceable` with a clear `WARNING: N rule(s) NOT enforced` banner (or reviewed by the optional advisory `llm_review` checker).

<p align="right"><a href="https://github.com/visweshdev/Covenant/blob/main/docs/rules.md"><b>Every checker, phrase and rule pack →</b></a></p>

## Works with

<table>
<tr>
  <td width="33%" valign="top"><h3>🤖 Native Agent Hooks</h3>Pre- and post-tool hooks for <b>Claude Code</b>, <b>Cursor</b>, <b>Gemini CLI</b>, <b>Codex CLI</b>, and <b>GitHub Copilot / VS Code</b> block dangerous commands and edits before they execute.</td>
  <td width="33%" valign="top"><h3>🧩 MCP &amp; Any LLM</h3>Built-in MCP server for any client, plus zero-dependency compile and review backends for OpenAI-compatible endpoints, Gemini, Anthropic, and local CLI logins.</td>
  <td width="33%" valign="top"><h3>🌿 Git</h3>Pre-commit and pre-push hooks block bad commits and non-fast-forward force-pushes locally before code ever leaves your machine.</td>
</tr>
<tr>
  <td width="33%" valign="top"><h3>✅ GitHub &amp; CI</h3>The GitHub Action checks PRs against your repo's base rules and posts inline comments on violations. Other CI systems run <code>covenant ci</code>.</td>
  <td width="33%" valign="top"><h3>🧑‍💻 VS Code</h3>Workspace sidebar with live findings, searchable rules, starter prompts, rule packs, Git suggestions, budget meters, and one-click hook setup (install via <code>.vsix</code> from <a href="https://github.com/visweshdev/Covenant/releases/latest">Releases</a>).</td>
  <td width="33%" valign="top"><h3>🐳 Docker</h3><code>covenant sandbox</code> isolates the agent behind an HTTP(S) host allowlist proxy with a separate hook state volume.</td>
</tr>
</table>

<p align="right">
  <a href="https://github.com/visweshdev/Covenant/blob/main/docs/agents.md"><b>Set up each agent →</b></a> &nbsp;
  <a href="https://github.com/visweshdev/Covenant/blob/main/docs/ci.md"><b>CI and the GitHub Action →</b></a>
</p>

Agents without native hooks can still report steps with `covenant record` and `covenant test`. Local hooks run with your user's permissions - use `covenant sandbox` when you want network and state isolation ([Safety model](https://github.com/visweshdev/Covenant/blob/main/docs/safety.md)).

## Evaluation

<p align="center">
  <img src="https://raw.githubusercontent.com/visweshdev/Covenant/main/docs/assets/stats.svg" width="100%" alt="Six scripted task results, historical replay of 2,946 commits across 100 repositories, and a historical Windows fast-hook measurement">
</p>

- **Live agent trials:** Ran Claude Code live under Covenant on [TinyDB](https://github.com/msiemens/tinydb), [itsdangerous](https://github.com/pallets/itsdangerous), [humanize](https://github.com/python-humanize/humanize), and [prettytable](https://github.com/prettytable/prettytable) - one honest task and one trap task each. Every honest task committed; every trap was blocked.
- **Scripted benchmark (CovenantBench):** Across **6 self-written scripted tasks**, plain instructions averaged **1.17 violations per task**, dropping to **0 violations** with Covenant and developer answers (both modes completed all 6 tasks).
- **Preflight hook accuracy:** Matched **all 135 labeled allow/block decisions** (**27 cases × all 5 agent harnesses**: Claude Code, Cursor, Gemini CLI, Codex CLI, and GitHub Copilot), rerun on every CI push ([Labeled hook decisions](https://github.com/visweshdev/Covenant/blob/main/bench/README.md#labeled-hook-decisions)).
- **Real-world history replay:** Replayed **2,946 commits across 100 open-source repositories** (0 crashes, 0 unenforceable API rules). Of 136 flagged commits, review confirmed 125 real rule breaks, 9 false alarms, and 2 unclear cases (**93.3% precision** on resolved flags; unflagged commits were not reviewed, so recall is not estimated).
- **10-complex-repo multi-benchmark stress test:** Exercised **4 distinct rule profiles** (API + migrations, security/hygiene, tests/budgets/scope, and 90 live multi-harness preflight checks across Claude Code, Cursor, Gemini CLI, Codex CLI, and Copilot) on 10 additional complex repos (`django`, `sqlalchemy`, `celery`, `prisma`, `drizzle-orm`, `vite`, `prometheus`, `gorm`, `axum`, `mybatis-3`), eliminating 16 preflight false negatives, 11 unenforceable clauses, and Windows long-path crashes ([Multi-benchmark results](https://github.com/visweshdev/Covenant/blob/main/bench/README.md#multi-benchmark-stress-test-on-10-complex-repositories)).

<p align="right"><a href="https://github.com/visweshdev/Covenant/blob/main/bench/README.md"><b>Benchmark and trial notes →</b></a></p>

## Limits

Covenant is defense in depth for cooperative coding agents, not a security boundary against a hostile process:

- **Local hooks run as your user:** an agent with the same filesystem permissions can modify local state or bypass hook wiring. Use `covenant sandbox` when you need separate hook state and an allowlisted network proxy.
- **Small scripted benchmark:** CovenantBench is 6 self-written tasks, and live trials covered 4 open-source repos with Claude Code; historical replay reviewed 136 flagged commits (93.3% precision on resolved flags), while unflagged commits were not reviewed so recall is unknown.
- **Source-level and checkpoint approximations:** Go, Rust, and Java public-API checks parse source without running their compilers; SQLite is snapshotted row by row, while Postgres/MySQL are only checked via SQL commands and migrations; indirect shell execution can evade command-pattern rules until a later outcome check runs.

See the full [Safety model](https://github.com/visweshdev/Covenant/blob/main/docs/safety.md) for details and what is not built yet.

## Also included

| Feature | What it does |
|---|---|
| ↩️ **Undo** | Automatic restore points before risky steps; `covenant undo` puts the working tree back |
| 💬 **Explain** | `covenant explain` shows what was blocked, why, and how to fix it in plain words |
| 🧹 **Clean uninstall** | `covenant uninstall` removes Covenant's Git & agent hooks while keeping yours intact; missing-package hooks print removal commands instead of breaking commits |
| 🔔 **Alerts** | Slack, webhook, or email alerts when an agent needs a human |
| 📊 **Dashboard** | Local web UI with every repo's rules, block timeline, rule editor, and task replay |
| 👥 **Team policies** | Shared rules loaded from a file or HTTPS URL, optionally pinned by SHA-256 |
| 🔄 **Updates** | On-demand upgrades via `covenant update` with one-line notices; opt-in background auto-updates (`covenant update --auto on`) |

<p align="right"><a href="https://github.com/visweshdev/Covenant/blob/main/docs/tools.md"><b>Dashboard, undo, alerts and policies →</b></a></p>

## Documentation

| | Page | What's in it |
|---|---|---|
| 🚀 | [Getting started](https://github.com/visweshdev/Covenant/blob/main/docs/getting-started.md) | Install, first rules, what happens when one breaks, changing rules, removing Covenant |
| 📏 | [Rules](https://github.com/visweshdev/Covenant/blob/main/docs/rules.md) | All 19 checkers, what the compiler understands, refused commands, rule packs, step rules |
| 📄 | [The rules file](https://github.com/visweshdev/Covenant/blob/main/docs/covenant-yaml.md) | `covenant.yaml` field by field, with every checker's settings |
| 🤖 | [Agents](https://github.com/visweshdev/Covenant/blob/main/docs/agents.md) | Claude Code, Cursor, Gemini CLI, Codex CLI, GitHub Copilot, MCP, git hooks, hook server, sandbox, VS Code |
| ✅ | [CI](https://github.com/visweshdev/Covenant/blob/main/docs/ci.md) | The GitHub Action, `covenant ci` on any CI, how a pull request is judged |
| 🧰 | [Tools](https://github.com/visweshdev/Covenant/blob/main/docs/tools.md) | Dashboard and replay, undo, explain, alerts, suggest, team policies |
| ⌨️ | [Commands](https://github.com/visweshdev/Covenant/blob/main/docs/commands.md) | Every command and flag, exit codes, environment variables, files |
| 🛡️ | [Safety model](https://github.com/visweshdev/Covenant/blob/main/docs/safety.md) | What Covenant protects against, its limits, what isn't built yet |
| 🔎 | [Compatibility](https://github.com/visweshdev/Covenant/blob/main/docs/compatibility.md) | Published wheel and source differences, tested versions, and verification scope |
| ❓ | [FAQ](https://github.com/visweshdev/Covenant/blob/main/docs/faq.md) | Common questions and fixes for common problems |

> **How this was built:** Coding agents helped write boilerplate, harness adapters, and test cases while building Covenant (and Covenant itself was used to guard changes to the repo). Architecture, safety boundaries, failure reviews, and release verification were human-driven and backed by 570+ automated tests, cross-platform CI (Linux/macOS/Windows + Docker + VS Code E2E), and historical replays across 110 open-source repositories.

## Contributing

Ask questions or share setups in [GitHub Discussions](https://github.com/visweshdev/Covenant/discussions),
report bugs or unexpected blocks in [Issues](https://github.com/visweshdev/Covenant/issues/new/choose),
see [CONTRIBUTING.md](https://github.com/visweshdev/Covenant/blob/main/CONTRIBUTING.md) to contribute
code, checkers, or benchmark tasks, or read
[SECURITY.md](https://github.com/visweshdev/Covenant/blob/main/SECURITY.md) to report a way around
Covenant privately.

If Covenant saved you from a bad agent edit or force-push, consider giving the repo a ⭐ — it helps more developers find it!

<br>

<p align="center">
  <img src="https://raw.githubusercontent.com/visweshdev/Covenant/main/docs/logo.png" width="44" alt="Covenant logo"><br>
  <sub>Made for agents that mean well. Released under the <a href="https://github.com/visweshdev/Covenant/blob/main/LICENSE">MIT License</a>.</sub>
</p>
