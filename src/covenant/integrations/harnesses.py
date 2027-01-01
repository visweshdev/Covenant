"""Registry and shared dispatch for all supported coding agent harnesses."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from ..paths import default_state_dir
from ..runtime import Runtime
from .claude_code import ClaudeAdapter
from .codex_cli import CodexCliAdapter
from .copilot import CopilotAdapter
from .cursor import CursorAdapter
from .gemini_cli import GeminiCliAdapter
from .hook_engine import HookEngine, HookOutcome, NormalizedEvent


class HarnessAdapter(Protocol):
    name: str
    label: str

    def config_paths(self, repo: Path) -> list[Path]: ...

    def detect(self, repo: Path) -> bool: ...

    def is_installed(self, repo: Path) -> bool: ...

    def decode(self, payload: dict[str, Any]) -> NormalizedEvent | None: ...

    def encode(self, outcome: HookOutcome, raw_payload: dict[str, Any]) -> tuple[dict[str, Any], int]: ...

    def fail_closed_response(self, event_name: str, message: str) -> tuple[dict[str, Any], int]: ...

    def install(self, repo: Path, state_dir: Path | None = None, *, local: bool = True, fast: bool = True) -> Path: ...

    def uninstall(self, repo: Path) -> list[Path]: ...


HARNESSES: dict[str, HarnessAdapter] = {
    "claude": ClaudeAdapter(),
    "cursor": CursorAdapter(),
    "gemini": GeminiCliAdapter(),
    "codex": CodexCliAdapter(),
    "copilot": CopilotAdapter(),
}

HARNESS_NAMES = tuple(HARNESSES)


def get_harness(name: str) -> HarnessAdapter:
    key = name.strip().lower()
    if key in ("claude-code", "claude_code"):
        key = "claude"
    elif key in ("gemini-cli", "gemini_cli"):
        key = "gemini"
    elif key in ("codex-cli", "codex_cli"):
        key = "codex"
    elif key in ("vscode", "github-copilot"):
        key = "copilot"
    adapter = HARNESSES.get(key)
    if adapter is None:
        raise ValueError(f"unknown harness {name!r}; choose from {', '.join(HARNESS_NAMES)}")
    return adapter


def detect_harnesses(repo: Path) -> list[str]:
    """Harnesses detected in `repo` (or on PATH). Falls back to `['claude']` if none found."""
    found = [name for name, adapter in HARNESSES.items() if adapter.detect(repo)]
    return found or ["claude"]


def harness_status(repo: Path) -> list[dict[str, Any]]:
    """Summary of every supported harness for `covenant status --format json` and editor UIs."""
    out: list[dict[str, Any]] = []
    for name, adapter in HARNESSES.items():
        paths = adapter.config_paths(repo)
        chosen = next((p for p in paths if p.is_file()), paths[0])
        config_rel = chosen.relative_to(repo).as_posix() if chosen.is_relative_to(repo) else chosen.as_posix()
        out.append({
            "id": name,
            "label": adapter.label,
            "installed": adapter.is_installed(repo),
            "detected": adapter.detect(repo),
            "config_path": config_rel,
        })
    return out


def uninstall_json_hooks(
    paths: list[Path],
    predicate: Callable[[dict[str, Any]], bool],
    *,
    remove_if_keys_subset: set[str] | None = None,
) -> list[Path]:
    """Remove matching Covenant hook entries from JSON config files, preserving user config."""
    removed: list[Path] = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8") or "{}")
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("hooks"), dict):
            continue
        hooks = data["hooks"]
        changed = False
        for event in list(hooks):
            entries = hooks[event]
            if not isinstance(entries, list):
                continue
            kept = [item for item in entries if not (isinstance(item, dict) and predicate(item))]
            if len(kept) != len(entries):
                changed = True
            if kept:
                hooks[event] = kept
            else:
                del hooks[event]
        if not changed:
            continue
        if not hooks:
            del data["hooks"]
        if not data or (remove_if_keys_subset is not None and set(data) <= remove_if_keys_subset):
            path.unlink(missing_ok=True)
        else:
            path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        removed.append(path)
    return removed


def uninstall_all(repo: Path) -> list[Path]:
    """Remove Covenant hook entries from all supported harness config files."""
    removed: list[Path] = []
    for adapter in HARNESSES.values():
        removed.extend(adapter.uninstall(repo))
    return removed


def hook_args(harness: str, repo: Path, state_dir: Path | None) -> list[str]:
    args = ["-m", "covenant", "--repo", repo.as_posix()]
    if state_dir:
        args += ["--state-dir", state_dir.as_posix()]
    return args + ["agent-hook", harness]


def fast_hook_args(harness: str, repo: Path, state_dir: Path | None) -> list[str]:
    client = Path(__file__).resolve().parent.parent / "hookclient.py"
    daemon = (state_dir or default_state_dir(repo)) / "daemon.json"
    args = [
        "-I", "-S", client.as_posix(),
        "--repo", repo.as_posix(),
        "--daemon-file", daemon.as_posix(),
        "--harness", harness,
    ]
    if state_dir:
        args += ["--state-dir", state_dir.as_posix()]
    return args + ["agent-hook", harness]


def _quote_arg(arg: str) -> str:
    if any(ch in arg for ch in (" ", "\t", '"', "'")):
        return '"' + arg.replace('"', '\\"') + '"'
    return arg


def shell_command(harness: str, repo: Path, state_dir: Path | None, *, fast: bool = True) -> str:
    """Single-string command for harnesses whose hook config accepts only `command` (no `args`)."""
    python = Path(sys.executable).as_posix()
    args = fast_hook_args(harness, repo, state_dir) if fast else hook_args(harness, repo, state_dir)
    return " ".join([_quote_arg(python), *(_quote_arg(a) for a in args)])


def handle_payload(harness: str, runtime: Runtime, payload: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Decode `payload` for `harness`, run `HookEngine`, and return `(json_reply, exit_code)`."""
    adapter = get_harness(harness)
    event = adapter.decode(payload)
    if event is None:
        return {}, 0
    outcome = HookEngine(runtime).handle(event)
    return adapter.encode(outcome, payload)


def run_harness_hook(
    harness: str,
    stdin_text: str,
    repo: Path | None,
    state_dir: str | None,
    covenant: str | None,
) -> tuple[dict[str, Any], int]:
    """Unified entry point for `covenant agent-hook <harness>` and `covenant claude-hook`."""
    adapter = get_harness(harness)
    try:
        payload = json.loads(stdin_text or "{}")
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    event_name = str(payload.get("hook_event_name") or payload.get("event") or "")
    try:
        root = repo or Path(payload.get("cwd") or ".")
        runtime = Runtime.open(root, covenant_path=covenant, state_dir=state_dir)
        if runtime is None:
            return {}, 0
        return handle_payload(harness, runtime, payload)
    except Exception as exc:  # noqa: BLE001 - fail closed where it matters
        message = f"Covenant hook error ({type(exc).__name__}: {exc})."
        return adapter.fail_closed_response(event_name, message)
