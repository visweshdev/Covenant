<p align="center"><img src="assets/headers/faq.svg" width="100%" alt="FAQ: answers to common questions and fixes for common problems."></p>

<p align="center"><sub><a href="../README.md">Covenant</a> › <a href="README.md">Docs</a> › FAQ</sub></p>

**On this page:** [Questions](#questions) · [Troubleshooting](#troubleshooting)

---

## Questions

<details>
<summary><b>Do I need an Anthropic API key?</b></summary>

No. Use `covenant compile --offline` for the built-in pattern extractor, or use any configured
provider: OpenAI-compatible (`OPENAI_API_KEY` or `COVENANT_LLM_BASE_URL` for Ollama/OpenRouter/vLLM),
Google Gemini (`GEMINI_API_KEY` / `GOOGLE_API_KEY`), Anthropic (`ANTHROPIC_API_KEY` with the
`anthropic` extra), or a logged-in CLI (`claude`, `codex`, `gemini`). `llm_review` shares the
same provider router. [Compiler options](rules.md#compiling)
</details>

<details>
<summary><b>Does it work with agents other than Claude Code?</b></summary>

Yes. Covenant ships first-class native lifecycle hooks for **Claude Code, Cursor, Gemini CLI,
Codex CLI, and GitHub Copilot / VS Code** (`covenant init --harness ...`), plus an MCP server
(`covenant mcp`), Git hooks, `covenant record`, and CI checks. [Integration coverage](agents.md)
</details>

<details>
<summary><b>Does it send my code anywhere?</b></summary>

Deterministic verifiers run locally with zero telemetry. Optional LLM-assisted compilation sends
your instruction and repository summary to your configured provider, and optional `llm_review`
sends a diff. Alerts and remote team policies use their configured destinations. Use `--offline`
with `COVENANT_NO_UPDATE=1` for zero outbound network calls.
</details>

<details>
<summary><b>How do I let the agent do something a rule forbids?</b></summary>

Change the rule: edit `covenant.yaml` and run `covenant start`, or use the
[dashboard](tools.md#dashboard). To add a rule without restarting, use `covenant amend`. Rules
can't be relaxed mid-task by editing the file alone; that's reported as tampering.
</details>

<details>
<summary><b>What happens when the agent keeps hitting the same rule?</b></summary>

After 5 blocks of the same rule, Covenant stops the agent and hands over to you. `covenant
explain` says what happened, and an [alert](tools.md#alerts) can tell you on Slack or by email.
</details>

<details>
<summary><b>Does it slow the agent down?</b></summary>

A historical Windows measurement recorded about 0.2 s per action with fast hooks.
Historical replay had a median of 2.2 s per commit across its sample. The [benchmark notes](../bench/README.md)
describe the separate measurements and what they include.
</details>

<details>
<summary><b>Can I use it in a monorepo?</b></summary>

Yes. Rules, hooks and CI work on the whole repository. Rust workspaces and multi-module Java
projects are detected automatically. The TypeScript API check finds the main or core package
(including pnpm `<repo>-core` and `@<repo>/*` layouts); for additional packages, set `entries`
on the rule. The Python check takes `package` and `root` (and checks `src/`, repo root, and `lib/`).
</details>

<details>
<summary><b>Is it safe to commit <code>covenant.yaml</code>?</b></summary>

Yes, and you should: CI reads it from the base commit. `covenant init` writes Claude Code
hooks to `.claude/settings.local.json` by default so machine-local paths aren't committed
(pass `--shared` if you explicitly want `.claude/settings.json`).
</details>

<details>
<summary><b>How do updates work, and how do I enable or disable auto-updates?</b></summary>

Interactive CLI commands check PyPI (`covenant-agents`) at most once every 6 hours from a
detached background worker and print a one-line notice to `stderr` (never `stdout`) when a newer
**stable** release is available (pre-releases and yanked versions are ignored). Automatic
background upgrades are **off by default**: run `covenant update` to upgrade on demand, run
`covenant update --auto on` (or set `COVENANT_AUTO_UPDATE=1`) to opt into background upgrades for
`pipx`, `uv tool`, virtualenv, and writable `pip` installs, or set `COVENANT_NO_UPDATE=1` to
disable update checks completely. Agent hooks, Git hooks, MCP, CI, sandboxes, editable source
checkouts, and externally managed system Pythons never auto-update.
</details>

## Troubleshooting

| Problem | Fix |
|---|---|
| `covenant: command not found` after installing | Open a new terminal. With pipx, run `pipx ensurepath` once |
| Windows install fails with a long-path error | Install into a short path (one dependency has very long file names), or turn on Windows long paths |
| Every commit is blocked with "run tests before committing" | Run the declared command: `covenant test`. Runs of a subset (`-k`, a single file) or with piped output don't count |
| The wrong test command was picked | Answer the compiler's question, or edit `params.test_cmd` on the relevant rule in `covenant.yaml` and run `covenant start` |
| "Don't change public APIs" is `unenforceable` | No package was found. Set `package`/`root` (Python), `entries` (TypeScript) or `language` (Go, Rust, Java) on the rule |
| TypeScript API check fails: typescript not found | Install the project's dependencies, or point `COVENANT_TYPESCRIPT` at any `typescript` package |
| An `INTEGRITY` problem after editing `covenant.yaml` | Expected: run `covenant start` to approve the new rules |
| I already use Git hooks | Use `covenant init --no-git`, then call `covenant hook pre-commit` and `covenant hook pre-push` from your hooks in Git's default directory. See [Git hooks](agents.md#git-hooks) for `core.hooksPath` behavior. |
| VS Code says Covenant isn't installed | Set `covenant.pythonPath` to the interpreter that can run `python -m covenant --version`. [Extension setup](../vscode-extension/README.md#get-started) |
| `compile` warns about `ANTHROPIC_BASE_URL` | Another tool exported it; set `COVENANT_ANTHROPIC_BASE_URL=https://api.anthropic.com` |
| Hooks feel slow | Make sure fast hooks are on (the default); `COVENANT_NO_DAEMON` should be unset |
| The dashboard shows nothing | Covenant shows repos it has enforced on this machine; run `covenant init` in one first |
| A rule fires on something that's fine | Check the evidence with `covenant explain`, adjust the rule's settings ([reference](covenant-yaml.md#checker-settings)), and please [open an issue](https://github.com/visweshdev/Covenant/issues) |

---

<table width="100%"><tr>
<td align="left"><a href="safety.md">← Safety model</a></td>
<td align="right"><a href="README.md">Docs home →</a></td>
</tr></table>
