# Compatibility and verification

Read the row for the version you use. `0.1.3` is the current PyPI release; `0.1.2` is the
previous release.

| Behavior | PyPI 0.1.2 | PyPI 0.1.3 (current) |
|---|---|---|
| Install the Anthropic SDK | Included in the base package | Install with `pip install 'covenant-agents[anthropic]'` |
| Install Git hooks over an existing hook | Replaces hooks in Git's default directory | Refuses to replace a hook owned by another tool |
| Install when `core.hooksPath` is configured | Use the default hook directory for Covenant's integrity checks | Installer refuses the redirected setup |
| Docker and `serve --start-task` | Earlier sandbox implementation | The hook image uses the installed package, and task approval runs before the agent starts |
| Grounding and API/diff verifiers | 50-repo replay hardening | 100-repo replay hardening (Rust/Java workspaces, pnpm TS monorepos, additional compatible-change rules, fast-path skip) |
| Native agent hooks | Claude Code only | Shared `HookEngine` + native hooks for Claude Code, Cursor, Gemini CLI, Codex CLI, and GitHub Copilot / VS Code |
| LLM compile & `llm_review` backends | Anthropic API and Claude Code CLI | Anthropic, OpenAI-compatible HTTP, Gemini REST, and `claude`/`codex`/`gemini` CLI logins (zero extra required deps) |
| Background self-updates | Manual upgrades only | Silent 6-hour background PyPI check & auto-update (`covenant update`, `--auto off`, `COVENANT_NO_UPDATE=1`) |
| VS Code extension | 0.1.2 tree view | 0.1.3 workspace sidebar with live findings, starter prompts, rule packs, Git suggestions, budget meters, multi-harness hook setup, and Python auto-discovery |

See [manual Git hook setup](agents.md#git-hooks) for existing hooks.

## Published `covenant-agents` 0.1.3

The current PyPI release (`0.1.3`, December 16, 2026) declares Python 3.11 or later and ships
with Trusted Publishing provenance attestations, plus matching GitHub Release wheel, source
archive, `covenant-0.1.3.vsix`, and moving `@v0` GitHub Action tag.
[PyPI release and provenance](https://pypi.org/project/covenant-agents/0.1.3/) ·
[GitHub Release v0.1.3](https://github.com/visweshdev/Covenant/releases/tag/v0.1.3)

*(The previous `0.1.2` wheel was verified on November 22, 2026 on Windows with CPython 3.13.15
and Git 2.55.0.windows.5 for the `0.1.1` → `0.1.2` upgrade, commit blocking/allowing, manual
hook integration, and removal.)*

## Current checkout (`main` after `0.1.3`)

On December 22, 2026, [PR #2](https://github.com/visweshdev/Covenant/pull/2) (`b565fa7`) passed
all 12 CI jobs (six Python matrix jobs across Ubuntu/macOS/Windows on Python 3.11 & 3.13, three
distribution checks, `quality`, Docker `sandbox`, and Linux VS Code `extension`) and added
post-`0.1.3` fixes from the 10-complex-repo multi-benchmark stress test: JSON-string `toolArgs`
decoding in Copilot hooks, `Effect(op="write")` blocking for new files inside protected
directories, workflow YAML `steps[*].run` parsing, nested Django migration discovery, Rust
private tuple-struct handling, `src/exports` TS barrels, and Windows `\\?\` long-path archive
handling.

| Surface | Versions or environment | Scope |
|---|---|---|
| Python and Git | Verified locally on Windows with CPython 3.13.15 and Debian with CPython 3.11.2. CI uses Python 3.11 and 3.13 on Ubuntu, macOS and Windows. | CLI and verifier suite. A separate Python 3.13 matrix installs the PyPI and candidate wheels and exercises real Git hooks. The candidate wheel passed the Windows smoke test without the Anthropic SDK. |
| Claude Code | Hook protocol fixtures, including Bash and PowerShell. The historical live trial reports Claude Sonnet 5 and did not record the client version. | File and shell preflight, post-action checks and task-end events when the configured client invokes them. |
| Cursor, Gemini CLI, Codex CLI, Copilot | Protocol fixtures, config installer idempotency, fail-closed exit codes, fast-daemon routing, and tamper detection in `tests/test_harnesses.py`. | Native pre/post tool hooks and task-end checks. Live client trials remain open as each client evolves its hook schema. |
| LLM backends | Mocked HTTP server and CLI runner fixtures in `tests/test_llm_backends.py` covering OpenAI-compatible (`json_schema` + `json_object` fallback), Gemini REST, `codex exec`, and `gemini -p`. | `covenant compile`, `covenant amend`, and advisory `llm_review` without requiring extra SDKs. |
| MCP | The bundled JSON-RPC server negotiates `2025-06-18`, `2025-03-26` and `2024-11-05`. The Python suite uses protocol fixtures. | Client-initiated tools. Git hooks enforce Git checkpoints. External MCP clients still need version-specific verification. |
| VS Code | Extension declares VS Code `^1.100.0`. The integration suite passed on Linux with VS Code 1.100.3 under Xvfb. | Activation, diagnostics, protected-file status and read-only previews. Unit tests and packaging passed on Windows. The Windows integration run reached the preview before its extension host exited. |
| Docker | Docker Engine 29.9.2 and Compose 5.6.1 on Docker Desktop for Windows, with Claude Code 2.1.270 in the agent image | The three-service smoke test passed. It exercised the mounted state boundary, proxy allow and deny, CONNECT, blocked direct TCP access, Git enforcement and service failure handling. See the [safety model](safety.md#docker-verification) for limits. |

On early Python 3.11 builds that lack the standard archive data filter, benchmark and
TypeScript Git archive extraction accepts regular files and directories. Use an updated
Python 3.11 patch release or newer Python if a scanned archive uses symbolic links.
See the [CI workflow](../.github/workflows/ci.yml) for the matrix and the
[evaluation results](../bench/README.md) for benchmarks separate from compatibility checks.
