<p align="center"><img src="assets/headers/commands.svg" width="100%" alt="Commands: every command, flag, environment variable and file."></p>

<p align="center"><sub><a href="../README.md">Covenant</a> › <a href="README.md">Docs</a> › Commands</sub></p>

`covenant <command> --help` shows the same details in the terminal.

**On this page:** [Global flags](#global-flags) · [Rules](#set-up-and-rules) ·
[During a task](#during-a-task) · [Integrations](#integrations) · [Benchmark](#benchmark) ·
[Exit codes](#exit-codes) · [Environment variables](#environment-variables) · [Files](#files)

---

## Global flags

These go before the command: `covenant --repo ../api status`.

| Flag | Default | Meaning |
|---|---|---|
| `--repo PATH` | current folder | The repository to act on |
| `--covenant FILE` | `<repo>/covenant.yaml` | Explicit rules file, resolved relative to the shell's working directory |
| `--state-dir DIR` | `~/.covenant/workspaces/<repo>-<hash>` | Task state location. Relative paths start at the shell's working directory |
| `--version` | | Print the version |

## Set up and rules

| Command | What it does | Flags |
|---|---|---|
| `covenant compile "<instruction>"` | Writes `covenant.yaml` from plain English | `--pack NAME` (repeatable), `--offline`, `--backend auto\|anthropic\|api\|openai\|gemini\|claude-code\|codex-cli\|gemini-cli\|offline`, `--model`, `--no-review`, `--unattended`, `--answer Q1=2`, `--yes`, `--strict`, `--dry-run`, `--format text\|json` |
| `covenant packs` | Lists the rule packs and what's in them | |
| `covenant suggest` | Proposes rules from the repo's history | `--github`, `--limit N` (default 500), `--format text\|json` |
| `covenant validate` | Checks `covenant.yaml` without starting anything | |
| `covenant init` | Validates, installs git and native agent hooks, starts a task | `--harness auto\|all\|none\|claude\|cursor\|gemini\|codex\|copilot` (repeatable), `--local` (default), `--shared`, `--strict`, `--no-claude`, `--no-git`, `--no-fast-hooks` |
| `covenant uninstall` | Removes Covenant's Git hooks and agent hooks from this repo and stops its daemon | `--purge` / `--remove-state` |
| `covenant start` | Approves the current `covenant.yaml` and begins a fresh task | |
| `covenant amend "<instruction>"` | Adds rules mid-task and keeps existing history | `--pack NAME` (repeatable), `--offline`, `--backend auto\|anthropic\|api\|openai\|gemini\|claude-code\|codex-cli\|gemini-cli\|offline`, `--model`, `--no-review`, `--unattended`, `--answer Q1=2`, `--yes`, `--dry-run` |

For automation, `compile --unattended --yes` accepts conservative answers and writes
the file. Use `compile --dry-run --format json` to inspect a draft without writing it.
For a pack-only amendment, pass an empty instruction where supported by your shell or
combine the pack with a real instruction.

## During a task

| Command | What it does | Flags |
|---|---|---|
| `covenant status` | The rules and what the agent has done | `--format text\|json` |
| `covenant check` | Runs every check now | `--preview` (what a commit would face, with no rollbacks and no strike against the agent) |
| `covenant test` | Runs the declared test command and records the result | |
| `covenant explain` | Why something was blocked and what can be done | `-n N`, `--format text\|json` |
| `covenant snapshots` | Lists restore points | |
| `covenant snapshot [LABEL]` | Takes a restore point now | Optional label (default `taken by hand`) |
| `covenant undo [ID]` | Restores a restore point (default: the latest) | `--yes` |
| `covenant alerts [show\|test]` | Shows alert settings by default or sends a test alert | |
| `covenant dashboard` | Opens the local dashboard | `--port` (8765), `--no-open`, `--read-only` |
| `covenant update` | Checks PyPI for updates, upgrades Covenant, or toggles background auto-updates | `--check`, `--auto on\|off`, `--status` |
| `covenant record ...` | Tells Covenant what an agent did, for agents without hooks: `edit PATH`, `run CMD --exit-code N`, `commit [--sha]`, `push [--remote]`, `effect OP TARGET [--db]` | |

## Integrations

| Command | What it does | Flags |
|---|---|---|
| `covenant ci` | Checks a pull request | `--base REF`, `--format text\|github\|json`, `--no-tests`, `--comment` |
| `covenant mcp` | Runs the MCP server on stdio | |
| `covenant serve` | Runs the hook server | `--port` (8787), `--bind` (127.0.0.1), `--url`, `--install` or `--start-task` (current source) |
| `covenant sandbox [-- CMD]` | Runs the agent in Docker with an allowlisted HTTP(S) proxy and separate hook state | `--allow HOST` (repeatable), `--print` |
| `covenant install-hooks` | Installs only the git hooks | |
| `covenant install-harness NAME` | Installs native hooks for `claude`, `cursor`, `gemini`, `codex`, `copilot`, or `all` | `--local` (default), `--shared`, `--no-fast-hooks` |
| `covenant install-claude` | Alias for `covenant install-harness claude` | `--local` (default), `--shared`, `--no-fast-hooks` |
| `covenant hook pre-commit\|pre-push` | What the git hooks run; call it from another hook manager | |
| `covenant agent-hook HARNESS` | What native agent hooks run (`claude`, `cursor`, `gemini`, `codex`, `copilot`; reads JSON on stdin) | |
| `covenant claude-hook` | Alias for `covenant agent-hook claude` | |
| `covenant daemon` | The background process behind the fast hooks (started automatically) | `--idle SECONDS` (1800) |

## Benchmark

| Command | What it does | Flags |
|---|---|---|
| `covenant bench run` | Runs CovenantBench tasks | `--mode prompt\|covenant\|covenant-unattended\|groundtruth` (required, repeatable), `--agent scripted\|command`, `--agent-cmd` or repeatable `--agent-arg`, `--agent-name`, `--agent-hooks git\|claude\|cursor\|gemini\|codex\|copilot\|all`, `--llm`, `--only` (repeatable), `--tasks`, `--out` |
| `covenant bench report FILE...` | Scores result files | |
| `covenant bench replay [repos.txt]` | Judges real repos' recent commits with the CI check, running nothing from them | `--commits` (30), `--jobs` (4), `--only`, `--work`, `--out`, `--report FILE` |

See the [benchmark README](../bench/README.md) for examples, defaults and released-version
differences.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Clean |
| `1` | Violations: the agent should revise |
| `2` | Needs a human |
| `3` | Setup or configuration error |

This table describes Covenant's local enforcement decisions. `covenant ci` returns `1`
for any report, including one that requires human review. `covenant sandbox` returns its
agent command's exit status after a successful launch. Inspect the report produced by
`covenant bench run` for task outcomes.

## Environment variables

| Variable | What it does |
|---|---|
| `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN` | Use the Anthropic API for compilation and review (requires the `anthropic` extra on current source) |
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` | Use OpenAI or an OpenAI-compatible endpoint for compilation and review (zero extra dependencies) |
| `GEMINI_API_KEY` / `GOOGLE_API_KEY` | Use the Google Gemini REST API for compilation and review (zero extra dependencies) |
| `COVENANT_LLM_BACKEND` / `COVENANT_LLM_MODEL` | Default LLM backend and model for `compile` and `llm_review` |
| `COVENANT_LLM_BASE_URL` / `COVENANT_LLM_API_KEY` | Custom OpenAI-compatible base URL (e.g., Ollama, vLLM, OpenRouter) and optional API key |
| `COVENANT_GEMINI_BASE_URL` | Override the Google Gemini REST API base URL |
| `COVENANT_ANTHROPIC_BASE_URL` | Overrides `ANTHROPIC_BASE_URL` for Covenant only (`compile` warns when that points away from Anthropic) |
| `COVENANT_REVIEW_BACKEND` / `COVENANT_REVIEW_MODEL` | Override the backend and model for `llm_review` |
| `COVENANT_HOME` | Where state is kept (default `~/.covenant`) |
| `COVENANT_AGENT` | This agent's name, for path ownership rules |
| `COVENANT_POLICY` | Team policies applied to every repo on this machine |
| `COVENANT_SNAPSHOTS` | `0` turns restore points off |
| `COVENANT_NO_DAEMON` | Set to run every hook in a fresh Python instead of the daemon |
| `COVENANT_NO_UPDATE` | `1` disables background update checks, auto-updates, and update notices |
| `COVENANT_AUTO_UPDATE` | `1` opts into background upgrades (`0` disables them; off by default) |
| `COVENANT_UPDATE_INTERVAL_SECONDS` | Override the 6-hour (`21600`) interval between background PyPI update checks |
| `COVENANT_UPDATE_URL` | Override the PyPI JSON endpoint used for update checks (primarily for testing) |
| `COVENANT_SLACK_WEBHOOK`, `COVENANT_ALERT_WEBHOOK`, `COVENANT_ALERT_EMAIL` | Where alerts go |
| `COVENANT_SMTP_PASSWORD` | The SMTP password for email alerts (the variable name can be changed in `alerts.yaml`) |
| `COVENANT_HOOK_TOKEN` | The hook server's token (set by the sandbox) |
| `CLAUDE_CODE_OAUTH_TOKEN` | Claude Code token passed through to the sandbox agent |
| `COVENANT_TYPESCRIPT` | A `typescript` package to use when the project has none installed |
| `GITHUB_TOKEN` / `GH_TOKEN` | Lets `covenant ci --comment` post to the pull request |
| `GITHUB_BASE_REF`, `GITHUB_EVENT_PATH`, `GITHUB_REPOSITORY`, `GITHUB_STEP_SUMMARY` | GitHub Actions context for base detection, PR comments and the job summary |

`suggest --github` uses the `gh` CLI's own login.

## Files

| Where | What |
|---|---|
| `covenant.yaml` | The rules ([reference](covenant-yaml.md)) |
| `.git/hooks/pre-commit`, `pre-push` | The git hooks |
| `.claude/settings.local.json` (default; or `settings.json` with `--shared`) | Claude Code hooks |
| `.cursor/hooks.json`, `.gemini/settings.json`, `.codex/hooks.json`, `.github/hooks/covenant.json` | Native hooks for Cursor, Gemini CLI, Codex CLI, and GitHub Copilot / VS Code |
| `~/.covenant/workspaces/<repo>-<hash>/` | The task's state: `session.json`, `trace.jsonl`, `reports.jsonl`, the approved rules, snapshots, `backups/` (copies saved before any rollback), `history/` (last 30 tasks) |
| `refs/covenant/snapshots/*` (in the repo) | Local restore refs outside ordinary branch pushes |
| `<state-dir>/sandbox/` | Generated Compose configuration, hook files and local hook token |
| `~/.covenant/alerts.yaml` | Alert settings ([format](tools.md#alerts)) |
| `~/.covenant/policies/` | Cached team policies fetched from https |
| `~/.covenant/update-state.json` | Cached PyPI update check state, pending update notice, and auto-update preference |

---

<table width="100%"><tr>
<td align="left"><a href="tools.md">← Tools</a></td>
<td align="right"><a href="safety.md">Safety model →</a></td>
</tr></table>
