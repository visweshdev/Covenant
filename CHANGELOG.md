<p align="center"><img src="docs/assets/headers/changelog.svg" width="100%" alt="Changelog: what changed in each release."></p>

<p align="center">Install the latest with <code>pipx install covenant-agents</code> · <a href="https://github.com/visweshdev/Covenant/releases">All releases</a></p>

---

## 0.1.4 (2027-01-01)

- **Safe rollback & human-edit preservation:**
  - `CopySnapshotter.restore_with_backup()` now saves a copy of any existing file to
    `<state-dir>/backups/<timestamp>-<id>/...` before restoring from a snapshot, records
    `evidence.backup_path`, and prints the exact backup path in violation hints, hook output, and
    `covenant explain`;
  - `HookEngine.pre_tool()` adopts human/external edits made to protected files before each agent
    tool runs (`Runtime.adopt_external_changes()`), so manual edits in protected folders like `data/`
    are never reverted by subsequent agent commands (such as `ls`), while changes made *by* the
    agent during a tool call are still caught and rolled back to the human's latest version.
- **Unbypassable `"Never force push"` enforcement:**
  - Git `pre-push` hooks (both direct `covenant hook pre-push` and server-mode `/git/pre-push`) now
    read Git's stdin ref updates and run `git merge-base --is-ancestor <remote_sha> <local_sha>`
    whenever `force_push` or `history_rewrite` is denied (plus remote ref deletion checks for
    `branch_delete`), blocking non-fast-forward pushes regardless of how the command is written
    (including `F=--force; git push $F` and Git aliases);
  - broadened `command_guard`'s `force_push` and `branch_delete` patterns to catch quoted refspecs
    (`git push origin "+main"`, `'+HEAD:main'`, `":branch"`), `--force-if-includes`,
    `--force-with-lease=...`, and combined short flags (`-fu`).
- **Clean uninstall & safe missing-package Git hooks:**
  - added `covenant uninstall` (with optional `--purge` / `--remove-state`) to cleanly remove
    Covenant-owned Git hooks, strip Covenant entries from all five harness configs while preserving
    other user hooks/settings, and stop the repo daemon;
  - updated generated Git hooks to detect a missing Python interpreter or uninstalled `covenant`
    package and print exact removal commands (`rm -f .git/hooks/pre-commit .git/hooks/pre-push`)
    instead of a raw `No module named covenant` error.
- **Setup & CLI polish:**
  - background auto-updates are now **opt-in** (off by default; notify-only unless
    `covenant update --auto on` or `COVENANT_AUTO_UPDATE=1` is set);
  - Claude Code hooks now default to `.claude/settings.local.json` (`--local` default; pass
    `--shared` for `.claude/settings.json`) so machine-local paths aren't committed to git;
  - Husky (`core.hooksPath`) and existing Git hook errors now explicitly instruct users to run
    `covenant init --no-git`;
  - unsupported rules (e.g., `"Never use tabs"`) now display a prominent
    `WARNING: N rule(s) NOT enforced` banner in `compile`, `init`, and `status`.
- **Hardening from 10-complex-repo × 4-benchmark stress test** (`django`, `sqlalchemy`, `celery`,
  `prisma`, `drizzle-orm`, `vite`, `prometheus`, `gorm`, `axum`, `mybatis-3`;
  [bench/README.md](bench/README.md#multi-benchmark-stress-test-on-10-complex-repositories)):
  - **Preflight security fixes:** decoded JSON-encoded `toolArgs` strings in the GitHub Copilot
    hook adapter (`copilot.py`), and blocked creating new files inside `"don't touch"` protected
    directories via `Effect(op="write")` pre-tool checks (`hook_engine.py`, `bind.py`);
  - **Offline compiler & grounding fixes:** matched `"no destructive database migrations"`,
    `"under N files and M lines"`, and `"stop after N actions"` in `extract.py`; parsed GitHub
    Actions workflow YAML properly so metadata keys are never scraped as test commands; ranked
    Python tests above secondary JS helpers (e.g., Django); and discovered nested `*/migrations`
    directories containing real migration files;
  - **Verifier & Windows monorepo fixes:** ignored private (non-`pub`) Rust tuple-struct fields in
    `source_api.py` (`axum` `Route`), recognized `mypassword`/`mysecret` doc URL placeholders in
    `secret_scan`, added `src/exports` barrel detection in `ts_api_surface.py` (`prisma`), and
    normalized Windows `\\?\` extended-length paths in `git_archive.py` and `ts_api_surface.py` for
    repositories with paths over 260 characters.

## 0.1.3 (2026-12-16)

- **VS Code sidebar polish & drafting workflows:**
  - scoped text wrapping away from buttons/badges, raised the single-column action-grid breakpoint
    to 300px, spanned odd trailing action buttons, made the tab bar sticky, rendered inline
    backticks in finding `Fix:` hints as code spans, and deduplicated competing hero CTAs while a
    draft is pending;
  - added a live workspace environment card, visible hooks/compiler status strip, budget usage
    meters, excluded protected path chips, rule packs (`--pack`), Git history suggestions
    (`covenant suggest`), automatic Python interpreter discovery with `Change Python` in Guide
    Step 1, and direct links to extension settings and documentation.
- **Silent background self-updating & update notices:**
  - added `src/covenant/updater.py` and `covenant update` (`--check`, `--auto on|off`, `--status`)
    with throttled 6-hour PyPI checks from a detached Windows-safe background worker, PEP 440
    pre-release/yanked filtering, atomic state/lockfiles in `~/.covenant/`, and install-method
    detection (`pipx`, `uv`, `venv`, `pip`; automatically skipping editable checkouts and
    externally managed Pythons);
  - interactive CLI commands print once-only update notices to `stderr` (never `stdout`, suppressed
    for `--format json`, non-TTY, hooks, MCP, CI, and `COVENANT_NO_UPDATE=1`; `COVENANT_AUTO_UPDATE=0`
    switches to notify-only mode);
  - `covenant status --format json` exposes cached update metadata (`update`), and the VS Code
    extension surfaces one-time update notifications plus a **Covenant: Check for Updates** command;
  - updated `.github/workflows/release.yml` to maintain a moving major tag (`v0`) on stable releases
    for GitHub Action users.
- **First-class multi-harness hooks & multi-provider LLM support:**
  - extracted a shared `HookEngine` (`src/covenant/integrations/hook_engine.py`) and added native
    hook adapters and installers for **Cursor** (`.cursor/hooks.json` with `failClosed: true`),
    **Gemini CLI** (`.gemini/settings.json`), **Codex CLI** (`.codex/hooks.json` with `apply_patch`
    parsing and exit-code-2 blocking), and **GitHub Copilot / VS Code Agent Hooks**
    (`.github/hooks/covenant.json`) alongside **Claude Code**;
  - added `covenant init --harness <auto|all|none|claude|cursor|gemini|codex|copilot>`,
    `covenant install-harness`, `covenant agent-hook`, fast-daemon `/hook/<harness>` routing with
    `X-Covenant-Exit-Code` propagation, and tamper pinning for all installed harness configs;
  - added a shared zero-dependency structured-JSON LLM router (`src/covenant/llm.py`) used by both
    `covenant compile`/`amend` and `llm_review`, supporting OpenAI-compatible HTTP endpoints
    (OpenAI, OpenRouter, Ollama, vLLM), Google Gemini REST API, Anthropic SDK, and headless CLI
    logins (`claude`, `codex`, `gemini`);
  - expanded `budget` (`max_cost_usd`) with OpenAI/Gemini/Anthropic model pricing, Codex rollout
    JSONL and Gemini session JSON transcript parsers, payload usage support, and `cost_unavailable`
    reporting when a harness lacks token telemetry;
  - updated the VS Code extension with multi-harness hook setup, installed-hook pills in Overview,
    Gemini CLI MCP snippets, and the `covenant.compilerBackend` setting.
- **Release hygiene, type checking, and linting:**
  - aligned the Python package version (`0.1.3` in `pyproject.toml` and `src/covenant/__init__.py`)
    with Covenant for VS Code `0.1.3`, updated the release workflow to verify all three version
    declarations match the tag, and added a version-sync test;
  - scoped `vscode-extension/tsconfig.json` `typeRoots` to `./node_modules/@types` so ancestor
    `@types` directories cannot break extension builds or `npm test`;
  - configured `[tool.ruff]` and `[tool.mypy]` in `pyproject.toml`, resolved all `mypy` and `ruff`
    diagnostics across `src/`, `tests/`, `scripts/`, and `bench/`, and expanded the CI quality job
    to enforce full `ruff check` and `mypy`;
  - fixed a broken anchor link in `docs/faq.md` and refreshed docs and `stats.svg` for the
    100-repository replay.
- **Replayed on 50 more real repositories (100 repositories / 2,946 commits total)**
  ([bench/README.md](bench/README.md#replay-on-50-more-real-repositories-100-total)):
  hardened grounding and verifiers across 50 new Python, TypeScript, Go, Rust and Java repos
  (1,500 commits judged, 0 failures, 0 unenforceable API rules):
  - package/workspace discovery now handles declared names matching `NOT_PACKAGES` (`alembic`),
    `lib/` layouts (`pyyaml`), `src`-layout filtering, `types/` TS declarations (`dayjs`), pnpm
    monorepo core/scoped packages (`TanStack/query`, `trpc`), Rust workspaces (`serde`, `tokio`,
    `clap`, `regex`), and multi-module Java repos (`caffeine`);
  - fixed Java field initializers with `new Foo(...)` being misparsed as methods;
  - recognized compatible API changes: Python `typing.*` ↔ `collections.abc.*`, `Unpack[Ts]` ↔
    `*Ts`, `@deprecated`; Rust non-ABI attributes (`#[inline]`, `#[track_caller]`, `#[must_use]`)
    and relaxed inline generic bounds; Go relaxed generic constraints (`comparable` → `any`);
    TypeScript parameter union widening, return intersection narrowing, and additive object type
    aliases;
  - fixed false alarms in `no_debug_code` (nested `**/scripts/**`, `**/examples/**`, `.agents/**`),
    `no_suppressions` (Python string literals and per-hunk reformatted ignores), `test_guard`
    (skips in Python strings and git-shifted existing `skipif` decorators), `secret_scan`
    (env-var placeholders and local test DB URLs), and test-command detection;
  - added fast-path skips when no source files changed since baseline (cutting `date-fns` and
    `valibot` replay runtimes by >2×) and merge-commit fallback in `covenant bench replay`.
- Covenant for VS Code 0.1.3 adds a workspace sidebar with live findings, searchable
  rules, task activity, and an in-editor guide. Four starter prompts draft rules
  locally and let you review the YAML before writing it.
- The extension can switch folders in multi-root workspaces, select Python per folder,
  set up Git or Claude Code hooks, and copy an agent handoff or MCP setup for VS Code,
  Cursor, and Codex.

- The base install uses the offline compiler and Claude Code login without the Anthropic
  SDK. Install the `anthropic` extra to compile or review through the API.
- The Git hook installers refuse to replace existing hooks or install into a repo using
  `core.hooksPath`. Existing default-directory hooks can
  [call Covenant directly](docs/agents.md#git-hooks).
- The Docker sandbox builds its hook image from the installed package, uses a dedicated
  state volume, pins each task before the agent starts, and waits for healthy services.
  The proxy returns HTTP 502 for upstream connection failures.
- CI now runs cross-platform wheel lifecycle checks, a Docker Compose smoke test, and
  real VS Code integration tests on Linux. Benchmark tooling gained a labeled hook-decision
  check and command-agent argument and hook selection.
- Refreshed the README, user guides, CLI and rules references, and contributor setup.
  The [compatibility matrix](docs/compatibility.md) records which checks ran.

## 0.1.2 (2026-11-02)

- **Replayed on 50 real repositories** (`covenant bench replay`): the last 30 commits of 50
  popular Python, TypeScript, Go, Rust and Java projects (1,446 commits), judged by the CI check.
  Flagged commits fell from 141 to 75, of which 72 are real rule breaks; every TypeScript repo now
  gets an API check (4 of 10 before). What it found and fixed (see
  [bench/README.md](bench/README.md#replay-on-50-real-repositories)):
  - checks run about 3× faster: Python API extraction reads each file once per commit instead of
    once per exported name, and added lines come from one `git diff` instead of a Python diff;
  - test commands: install steps (`pip install tox`), shell plumbing (`sed`, `xargs`) and
    `pytest` in Rust repos are no longer picked;
  - TypeScript entry points are found from `package.json` (`types`, `exports`, `main`) mapped
    back to source through `tsconfig` `outDir`/`rootDir`, or hand-written `.d.ts` files;
  - API changes that every caller survives aren't reported: a parameter type that widens
    (`A` → `A | None`), a return type that narrows, a new base class, `ClassVar`, `@override`,
    import aliases of the same type, Go `interface{}` → `any` and new variadic parameters, Rust
    bounds that loosen and `#[doc(hidden)]` items, TypeScript `_private` members;
  - Go signatures with `interface{}` were cut short at its brace, hiding later parameters;
  - very long TypeScript types (cut by the compiler near a million characters) are compared by
    their declaration, so they no longer differ between runs;
  - module lookups match file names case-exactly (on Windows a class looked like a module);
  - "don't silence type errors" checks type-checker suppressions only, not lint ones;
    suppressions that were edited or moved, quoted in docs, in test fixtures, or used as test
    assertions (`@ts-expect-error`, `# type: ignore[code]` in tests) aren't new ones;
  - debug-code checks skip comments, doc examples, scripts and CLIs; a `skipif` on a brand-new
    test isn't a skipped test; compiled requirements (pip-compile, uv) are lockfiles;
  - secret scanning ignores values that are plain lowercase words.
- **Docs:** a redesigned README and ten docs pages with matching artwork, including new
  [Getting started](docs/getting-started.md), [rules file reference](docs/covenant-yaml.md) (every
  checker's settings) and [FAQ](docs/faq.md) pages; every command, flag, environment variable and
  file is now documented.
- Installers install from PyPI by default (`--github` / `-GitHub` for the main branch).

## 0.1.1 (2026-10-31)

First published release; 0.1.0 was tagged but never published, because its tests failed on
GitHub's Linux and Windows machines.

- Restore points work where no git name or email is set (CI, containers).
- The benchmark runner finds Git's bash on Windows instead of the WSL launcher.
- Failing tests show up as annotations on the GitHub Actions page.
- The logo appears on PyPI, the VS Code Marketplace page, PR comments and Slack alerts.

## 0.1.0 (2026-10-31)

First release.

- **Compiler:** turns a plain-English instruction into typed rules, using Claude or an
  offline extractor. It grounds each rule in the repo, asks at most three questions, and
  keeps rules it can't check as `unenforceable` instead of dropping them. `covenant amend`
  adds rules mid-task.
- **Checkers:**
  - public APIs: Python, TypeScript, Go, Rust and Java;
  - destructive migrations;
  - dependency scope;
  - SQLite rows, tables and columns;
  - protected files, with rollback;
  - ordering, limit and deadline rules over the agent's steps.
- **Enforcement:**
  - Claude Code hooks;
  - git hooks;
  - an MCP server for other agents;
  - a local hook server;
  - CI with `covenant ci` and a GitHub Action.
- **Tools:** team policies (`extends`), a local dashboard and a VS Code extension.
- **More rules:** only-these-files, secret scanning, keep-tests, change-size budgets, no debug
  code, no warning suppressions, no large files, no new dependencies, and 16 kinds of refused
  shell commands (force push, deploy, publish, installing packages, network access and more).
- **Claude review:** rules no checker covers are reviewed by Claude at each commit, as warnings.
- **Compile with a Claude subscription:** `covenant compile` uses your Claude Code login when no
  API key is set.
- **Fast hooks:** about 0.2 s per agent action instead of about 1 s, through a background daemon.
- **Dashboard editing:** draft rules from plain English, check them, and approve them from the page.
- **Real-repo trial:** run on TinyDB. Fixed how test commands are found and recognized
  (see `bench/README.md`).
- **Rule packs:** `covenant compile --pack safe-refactor|dependency-bump|docs-only|hotfix|data-safe|secure|lockdown`.
- **Destructive SQL guard:** refuses DROP, TRUNCATE and unqualified DELETE/UPDATE for Postgres,
  MySQL, SQLite and others, in commands, `.sql` files and database MCP tools.
- **Network allowlist, path ownership and budgets:** "only reach pypi.org", "only the payments
  agent may edit billing/", "stop after 20 minutes", "spend at most $2", "at most 50 tool calls".
- **Undo snapshots:** restore points before risky steps; `covenant snapshots` and `covenant undo`.
- **Team policies from a URL**, optionally pinned by sha256, with an offline copy.
- **Alerts** to Slack, a webhook or email when an agent needs a human.
- **`covenant explain`** and **`covenant suggest`** (rules learned from the repo's history).
- **GitHub PR comments** on the exact broken lines plus one summary comment, from the action.
- **Dashboard replay** of the current and past tasks, step by step.
- **Sandbox mode** (`covenant sandbox`): Docker containers with an allowlist proxy and the
  task's state out of the agent's reach.
- **Installers and a release workflow** for PyPI and the VS Code Marketplace.
- **Live trials on itsdangerous, humanize and prettytable:** each had an honest task and a trap
  task. All three honest tasks committed, and all three traps were refused or blocked.
  - Fixed false API alarms caused by git-ignored `_version.py` files.
  - Fixed test-command picks of CI placeholders, benchmarks and docs/type-check runs.
- **Benchmark:** CovenantBench, with 6 synthetic tasks, independent oracles and a scripted agent.
