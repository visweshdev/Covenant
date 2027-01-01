<p align="center"><img src="assets/headers/safety.svg" width="100%" alt="Safety model: what Covenant protects against, and where it stops."></p>

<p align="center"><sub><a href="../README.md">Covenant</a> › <a href="README.md">Docs</a> › Safety model</sub></p>

Covenant is designed to catch mistakes and shortcuts by cooperative coding agents. Its
coverage depends on the rules you approve and the integration that delivers each event.

**On this page:** [What it does](#what-it-does) · [Limits](#limits) · [Docker verification](#docker-verification) · [Not built yet](#not-built-yet)

---

## What it does

| | |
|---|---|
| 🧱 **Fails closed at covered checkpoints** | Preflight hook errors across all five native harnesses deny the tool call. Git hooks pointed at the hook server fail if it is unreachable. Deterministic verifier errors are reported using the rule's violation policy |
| 📌 **Pins the rules** | Starting a task approves the rules and records hashes for selected files (including installed harness configs). Later checkpoints report changes to pinned inputs and detect `disableAllHooks` or `core.hooksPath` |
| 🚫 **Guards its own files** | Native preflight checks refuse covered edits to rules, hooks, and state, plus hook-bypass commands (`--no-verify`, `-n`) and direct hook-token spoofing |
| 🗂️ **Keeps state outside the repo** | In `~/.covenant/workspaces/<repo>-<hash>` (move it with `COVENANT_HOME`); a file lock keeps parallel hooks from corrupting it |
| 🧑‍⚖️ **Hands over** | After 5 blocks of the same rule, or on a rule set to `ask_human`, the agent is stopped and the task is yours |
| 🔁 **Checks against base rules** | CI uses the rules at the merge base when present and reports changes to them. [CI behavior](ci.md#how-a-pull-request-is-judged) |
| 🌐 **Local service defaults** | The dashboard and daemon bind to loopback. The HTTP hook server binds to loopback by default and requires a bearer token for hook requests |
| 🔄 **Opt-in self-updates** | Background update checks run only from interactive CLI commands against stable PyPI releases, never inside agent/Git hooks, MCP, CI, sandboxes, or editable checkouts. Auto-upgrades are **off by default** (opt in with `covenant update --auto on` or `COVENANT_AUTO_UPDATE=1`; set `COVENANT_NO_UPDATE=1` to disable checks) |

## Limits

> [!WARNING]
> Local hooks run as your user. They can detect changes to pinned controls at a later checkpoint,
> but an agent with the same filesystem permissions can change local state or interfere with hook
> execution. [`covenant sandbox`](agents.md#sandbox) gives the hook service its own state volume and
> restricts the agent's network. Treat this as defense in depth for a cooperative coding agent.

- **Side effects** are found by comparing snapshots at supported checkpoints. Before rolling back a
  protected file, Covenant saves a backup copy under `<state-dir>/backups/` and prints its path;
  manual edits made between agent turns are adopted before each tool runs so user work is not
  reverted.
- **Databases:** SQLite databases are compared row by row. For other databases, Covenant sees the
  SQL the agent runs (commands, `.sql` files, database tools) and migrations, but not queries the
  app makes on its own.
- **Refused commands** expand simple shell variable assignments and quote/backslash splicing before
  matching documented patterns, and Git `pre-push` hooks verify commit ancestry directly
  (`git merge-base --is-ancestor`) so obfuscated force-pushes cannot slip past. Arbitrary indirect
  execution (such as writing a helper script) remains outside command-pattern coverage and relies on
  outcome checks, `covenant sandbox`, and `covenant ci`. Proxy decisions cover requests routed
  through the proxy.
- **API checks** read source, not compiled artifacts. Go, Rust and Java are read without a
  compiler: a careful approximation. TypeScript uses the TypeScript compiler, and very long types
  are compared by their declaration text.
- **Git hooks** enforce the checkpoints Git invokes. The current installer refuses to
  overwrite another tool's hooks. [Manual Git hook integration](agents.md#git-hooks)
- **Test events** depend on the integration reporting them. The sandbox agent can read the
  hook token from its settings. Use an independent test job when test provenance matters.
- **Replay precision:** historical reviews of [2,946 commits across 100 repositories](../bench/README.md#replay-on-50-real-repositories)
  (two 50-repo batches) found 125 rule breaks, 9 false alarms and 2 unclear cases among 136 flags
  (93.3% precision on resolved flags). The unflagged commits were unreviewed, so replay recall is unknown.

## Docker verification

The Compose smoke test builds the generated agent and hook images, starts the proxy and hook
service together, and runs the agent against a disposable Git repository. It checks the state mount
boundary, read-only configuration, allowed and denied proxy requests, HTTPS CONNECT, direct
TCP isolation from the test origin, a blocked Git change, a legitimate commit, an HTTP 502
from a failed upstream connection, and Git hook failure when the hook server stops.

Run `COVENANT_TEST_DOCKER=1 python -m pytest -q tests/test_docker_sandbox.py` with Docker Compose v2 or newer
and access to the image and package registries. See the [compatibility matrix](compatibility.md)
for verification status. Container escape resistance, DNS isolation and the behavior of allowed
remote services remain outside the smoke test's scope.

## Not built yet

- **Live database proxy:** row-level rollback of SQL as it runs against Postgres or MySQL,
  including queries the app makes on its own. Destructive SQL the agent runs is already refused,
  and SQLite is guarded row by row.
- **A real-repo CovenantBench with agents:** the replay covers 100 repositories' history, and live
  trials covered 4 with Claude Code; the proposal's 60–200 annotated agent tasks are curation work.
- **Monorepo-wide TypeScript API checks:** Rust workspaces and multi-module Java projects scan
  their workspace modules automatically, and TypeScript monorepos find the main/core package,
  but additional TypeScript packages in a monorepo still need `entries` set by hand.

Found a way around Covenant? Please report it privately; see [SECURITY.md](../SECURITY.md).

---

<table width="100%"><tr>
<td align="left"><a href="commands.md">← Commands</a></td>
<td align="right"><a href="faq.md">FAQ →</a></td>
</tr></table>
