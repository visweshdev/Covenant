# Compatibility and verification

Read the row for the version you use. `0.1.4` is the current release; `0.1.3` is the previous
PyPI release.

| Behavior | PyPI 0.1.3 | 0.1.4 (current) |
|---|---|---|
| Protected-file rollback | Restored baseline without backup; could revert hand edits on next command | Saves a backup copy under `<state-dir>/backups/` before every restore, prints its path, and adopts human edits before each agent tool runs |
| `"Never force push"` | Checked agent command patterns only (missed quoted `+ref` and shell-variable flags) | Checks quoted `"+ref"` / flags in `command_guard` AND enforces commit ancestry (`git merge-base --is-ancestor`) in Git `pre-push` hooks |
| Removing Covenant | Manual hook cleanup; `pip uninstall` left Git hooks failing with `No module named covenant` | `covenant uninstall` cleans Git & harness hooks cleanly; uninstalled Git hooks print exact removal commands |
| Background self-updates | Auto-update enabled by default | Opt-in only (`covenant update --auto on` or `COVENANT_AUTO_UPDATE=1`); notify-only by default |
| Claude Code hook config path | `.claude/settings.json` by default (`--local` opt-in) | `.claude/settings.local.json` by default (`--shared` opt-in for `.claude/settings.json`) |
| Existing Git hooks / Husky | Refused safely without naming the workaround flag | Refuses safely and explicitly suggests `covenant init --no-git` |
| Unsupported rules | Small warning line | Prominent `WARNING: N rule(s) NOT enforced` banner in `compile`, `init`, and `status` |
| Copilot & protected-dir preflight | Raw dict `toolArgs` only; new files in protected dirs not blocked up front | Decodes JSON-string `toolArgs`; blocks new files inside protected dirs (`Effect(op="write")`) |
| Install the Anthropic SDK | Install with `pip install 'covenant-agents[anthropic]'` | Same (`[anthropic]` extra; OpenAI/Gemini/CLI backends need no extra deps) |
| VS Code extension | 0.1.3 workspace sidebar | 0.1.4 workspace sidebar (aligned with `.claude/settings.local.json` default) |

See [manual Git hook setup](agents.md#git-hooks) for existing hooks.

## Release `covenant-agents` 0.1.4

`0.1.4` declares Python 3.11 or later, ships matching `covenant-agents` PyPI packages, GitHub
Release wheel/source archive, `covenant-0.1.4.vsix`, and updates the moving `@v0` GitHub Action
tag.

*(Previous releases: [PyPI 0.1.3](https://pypi.org/project/covenant-agents/0.1.3/) /
[GitHub Release v0.1.3](https://github.com/visweshdev/Covenant/releases/tag/v0.1.3).)*

## Verification matrix

On December 22, 2026, [PR #2](https://github.com/visweshdev/Covenant/pull/2) (`b565fa7`) passed
all 12 CI jobs (six Python matrix jobs across Ubuntu/macOS/Windows on Python 3.11 & 3.13, three
distribution checks, `quality`, Docker `sandbox`, and Linux VS Code `extension`) and added
10-complex-repo multi-benchmark hardening: JSON-string `toolArgs` decoding in Copilot hooks,
`Effect(op="write")` blocking for new files inside protected directories, workflow YAML
`steps[*].run` parsing, nested Django migration discovery, Rust private tuple-struct handling,
`src/exports` TS barrels, and Windows `\\?\` long-path archive handling. `0.1.4` adds the
pre-launch safety, `pre-push`, `covenant uninstall`, and UX fixes verified in
`tests/test_prelaunch_fixes.py`.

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
