"""Opt-in background self-updater and update notices for Covenant.

Checks PyPI (`covenant-agents`) at most once every 6 hours from a detached
background worker spawned by interactive CLI commands. Never runs inside agent
or Git hooks, MCP stdio, CI, or editable source checkouts, and fails open if
offline or if an upgrade cannot proceed.
"""

from __future__ import annotations

import ctypes
import importlib.metadata
import json
import os
import re
import shutil
import site
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from . import __version__
from .paths import covenant_home

PACKAGE_NAME = "covenant-agents"
PYPI_URL = f"https://pypi.org/pypi/{PACKAGE_NAME}/json"
DEFAULT_CHECK_INTERVAL = 21600  # 6 hours
LOCK_STALE_SECONDS = 600  # 10 minutes
HTTP_TIMEOUT_SECONDS = 3.0
UPGRADE_TIMEOUT_SECONDS = 120.0

INTERACTIVE_COMMANDS: frozenset[str] = frozenset({
    "status",
    "compile",
    "amend",
    "init",
    "start",
    "check",
    "validate",
    "test",
    "explain",
    "suggest",
    "packs",
    "snapshots",
    "snapshot",
    "undo",
    "alerts",
    "install-hooks",
    "install-harness",
    "install-claude",
})

_VERSION_RE = re.compile(
    r"^v?(?P<release>\d+(?:\.\d+)*)"
    r"(?:(?P<pre_kind>a|b|rc)(?P<pre_num>\d+))?"
    r"(?:\.post(?P<post>\d+))?"
    r"(?:\.dev(?P<dev>\d+))?$",
    re.IGNORECASE,
)

_PRE_ORDER = {"a": 0, "b": 1, "rc": 2}


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


def _falsy(value: str | None) -> bool:
    return (value or "").strip().lower() in ("0", "false", "no", "off")


def parse_version(raw: str) -> tuple[tuple[int, ...], int, int, int, int] | None:
    """Parse a PEP 440-like version into a comparable tuple, or None if invalid.

    Tuple shape: (release_tuple, stage, pre_num, post_num, dev_flag)
    where stage is: -1 for pure .dev, 0..2 for a/b/rc, 3 for final/post.
    """
    match = _VERSION_RE.match(raw.strip())
    if not match:
        return None
    release = tuple(int(part) for part in match.group("release").split("."))
    # Normalize trailing zeros so 1.0 == 1.0.0.
    while len(release) > 1 and release[-1] == 0:
        release = release[:-1]
    pre_kind = match.group("pre_kind")
    pre_num = int(match.group("pre_num")) if match.group("pre_num") is not None else 0
    post_num = int(match.group("post")) if match.group("post") is not None else -1
    dev_num = int(match.group("dev")) if match.group("dev") is not None else None

    if pre_kind is not None:
        stage = _PRE_ORDER[pre_kind.lower()]
    elif dev_num is not None and post_num < 0:
        stage = -1
    else:
        stage = 3

    # Non-dev sorts higher than dev within the same stage/post.
    dev_rank = dev_num if dev_num is not None else 10**9
    return (release, stage, pre_num, post_num, dev_rank)


def is_prerelease(raw: str) -> bool:
    match = _VERSION_RE.match(raw.strip())
    if not match:
        return True
    return match.group("pre_kind") is not None or match.group("dev") is not None


def is_newer(candidate: str, current: str) -> bool:
    """Return True if `candidate` is strictly newer than `current`."""
    cand = parse_version(candidate)
    curr = parse_version(current)
    if cand is None or curr is None:
        return False
    return cand > curr


def select_latest_stable(payload: dict[str, Any]) -> str | None:
    """Pick the highest non-prerelease, non-yanked version from a PyPI JSON payload."""
    releases = payload.get("releases")
    candidates: list[tuple[tuple[tuple[int, ...], int, int, int, int], str]] = []
    if isinstance(releases, dict):
        for ver, files in releases.items():
            if not isinstance(ver, str) or is_prerelease(ver):
                continue
            parsed = parse_version(ver)
            if parsed is None:
                continue
            if not isinstance(files, list) or not files:
                continue
            if all(isinstance(f, dict) and bool(f.get("yanked", False)) for f in files):
                continue
            candidates.append((parsed, ver))
    if candidates:
        candidates.sort(key=lambda item: item[0])
        return candidates[-1][1]

    # Only fall back to info.version when `releases` is missing/empty and not yanked.
    if not releases:
        info = payload.get("info")
        if (
            isinstance(info, dict)
            and not bool(info.get("yanked", False))
            and isinstance(info.get("version"), str)
            and not is_prerelease(info["version"])
            and parse_version(info["version"]) is not None
        ):
            return info["version"]
    return None


def _state_path(home: Path | None = None) -> Path:
    return (home or covenant_home()) / "update-state.json"


def _lock_path(home: Path | None = None) -> Path:
    return (home or covenant_home()) / "update.lock"


def _default_state() -> dict[str, Any]:
    return {
        "auto_update": False,
        "last_checked_at": 0.0,
        "latest_version": None,
        "notified_available": None,
        "pending_notice": None,
        "last_error": None,
    }


def load_state(home: Path | None = None) -> dict[str, Any]:
    """Load cached update state, falling back cleanly on missing or corrupt files."""
    state = _default_state()
    path = _state_path(home)
    if not path.is_file():
        return state
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return state
    if not isinstance(raw, dict):
        return state
    if isinstance(raw.get("auto_update"), bool):
        state["auto_update"] = raw["auto_update"]
    if isinstance(raw.get("last_checked_at"), (int, float)):
        state["last_checked_at"] = float(raw["last_checked_at"])
    if isinstance(raw.get("latest_version"), str) or raw.get("latest_version") is None:
        state["latest_version"] = raw.get("latest_version")
    if isinstance(raw.get("notified_available"), str) or raw.get("notified_available") is None:
        state["notified_available"] = raw.get("notified_available")
    if isinstance(raw.get("pending_notice"), dict) or raw.get("pending_notice") is None:
        state["pending_notice"] = raw.get("pending_notice")
    if isinstance(raw.get("last_error"), str) or raw.get("last_error") is None:
        state["last_error"] = raw.get("last_error")
    return state


def save_state(state: dict[str, Any], home: Path | None = None) -> None:
    """Persist update state atomically."""
    path = _state_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    merged = _default_state()
    merged.update(state)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def acquire_lock(home: Path | None = None, *, now: float | None = None) -> Path | None:
    """Acquire an exclusive lockfile for background updates, reclaiming stale locks."""
    path = _lock_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    ts = time.time() if now is None else now
    payload = json.dumps({"pid": os.getpid(), "started_at": ts})

    for _attempt in range(2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, payload.encode("utf-8"))
            finally:
                os.close(fd)
            return path
        except FileExistsError:
            stale = True
            try:
                raw_text = path.read_text(encoding="utf-8")
                if not raw_text:
                    # A concurrent worker may have just created the file before writing its payload.
                    try:
                        if (ts - path.stat().st_mtime) < 5.0:
                            stale = False
                    except OSError:
                        stale = True
                else:
                    existing = json.loads(raw_text)
                    if isinstance(existing, dict):
                        started = existing.get("started_at")
                        if isinstance(started, (int, float)) and not isinstance(started, bool) and (ts - float(started)) < LOCK_STALE_SECONDS:
                            stale = False
            except (OSError, ValueError):
                stale = True
            if not stale:
                return None
            try:
                path.unlink()
            except OSError:
                return None
        except OSError:
            return None
    return None


def release_lock(lock_path: Path | None) -> None:
    if lock_path is None:
        return
    try:
        lock_path.unlink()
    except OSError:
        pass


def _is_editable_dist() -> bool:
    try:
        dist = importlib.metadata.distribution(PACKAGE_NAME)
        direct_url = dist.read_text("direct_url.json")
    except (importlib.metadata.PackageNotFoundError, OSError):
        return False
    if not direct_url:
        return False
    try:
        data = json.loads(direct_url)
    except ValueError:
        return False
    return bool(isinstance(data, dict) and isinstance(data.get("dir_info"), dict) and data["dir_info"].get("editable"))


def _looks_like_source_checkout(package_file: Path) -> bool:
    resolved = package_file.resolve()
    # Layout: <repo>/src/covenant/__init__.py -> check parents for pyproject.toml naming covenant-agents.
    for parent in resolved.parents:
        pyproject = parent / "pyproject.toml"
        if pyproject.is_file():
            try:
                text = pyproject.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                return False
            return f'name = "{PACKAGE_NAME}"' in text or f"name = '{PACKAGE_NAME}'" in text
    return False


def _is_externally_managed() -> bool:
    candidates = [
        Path(sys.prefix) / "EXTERNALLY-MANAGED",
        Path(sys.prefix) / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "EXTERNALLY-MANAGED",
    ]
    return any(p.is_file() for p in candidates)


def detect_install_method(executable: str | None = None, package_file: Path | None = None) -> str:
    """Classify how Covenant is installed: editable, pipx, uv, venv, pip, or external."""
    pkg_file = package_file if package_file is not None else Path(__file__)
    if _looks_like_source_checkout(pkg_file) or _is_editable_dist():
        return "editable"

    exe = executable or sys.executable
    exe_norm = exe.replace("\\", "/").lower()
    if f"/pipx/venvs/{PACKAGE_NAME}/" in exe_norm:
        return "pipx"
    if f"/uv/tools/{PACKAGE_NAME}/" in exe_norm:
        return "uv"

    if sys.prefix != sys.base_prefix:
        return "venv"

    if _is_externally_managed():
        return "external"

    pkg_parent = pkg_file.resolve().parent.parent
    if not os.access(pkg_parent, os.W_OK):
        return "external"
    return "pip"


def _which_on_path(name: str) -> str | None:
    """Resolve `name` strictly from PATH directories, never from os.curdir (Windows CWD hijack guard)."""
    raw_path = os.environ.get("PATH", "")
    dirs = [
        entry for entry in raw_path.split(os.pathsep)
        if entry and entry.strip() not in (".", "..", "./", ".\\", "../", "..\\")
    ]
    if not dirs:
        return None
    found = shutil.which(name, path=os.pathsep.join(dirs))
    if not found:
        return None
    try:
        found_parent = Path(found).resolve().parent
        cwd_resolved = Path.cwd().resolve()
        if found_parent == cwd_resolved:
            resolved_dirs = {Path(d).resolve() for d in dirs}
            if cwd_resolved not in resolved_dirs:
                return None
    except OSError:
        pass
    return found


def upgrade_command(method: str, executable: str | None = None) -> list[str] | None:
    """Return the argv to upgrade Covenant for `method`, or None if manual upgrade is required."""
    exe = executable or sys.executable
    if method in ("editable", "external"):
        return None
    if method == "pipx":
        pipx_bin = _which_on_path("pipx")
        if pipx_bin:
            return [pipx_bin, "upgrade", PACKAGE_NAME]
        return [exe, "-m", "pip", "install", "--upgrade", "--quiet", PACKAGE_NAME]
    if method == "uv":
        uv_bin = _which_on_path("uv")
        if uv_bin:
            return [uv_bin, "tool", "upgrade", PACKAGE_NAME]
        return [exe, "-m", "pip", "install", "--upgrade", "--quiet", PACKAGE_NAME]
    if method == "venv":
        return [exe, "-m", "pip", "install", "--upgrade", "--quiet", PACKAGE_NAME]
    if method == "pip":
        cmd = [exe, "-m", "pip", "install", "--upgrade", "--quiet"]
        try:
            user_site = site.getusersitepackages()
            if user_site and str(Path(__file__).resolve()).startswith(str(Path(user_site).resolve())):
                cmd.append("--user")
        except (AttributeError, OSError):
            pass
        cmd.append(PACKAGE_NAME)
        return cmd
    return None


def updates_disabled(env: Mapping[str, str] | None = None) -> bool:
    environ = os.environ if env is None else env
    return (
        _truthy(environ.get("COVENANT_NO_UPDATE"))
        or _truthy(environ.get("CI"))
        or _truthy(environ.get("GITHUB_ACTIONS"))
        or bool(environ.get("PYTEST_CURRENT_TEST"))
    )


def auto_update_enabled(state: dict[str, Any], env: Mapping[str, str] | None = None) -> bool:
    environ = os.environ if env is None else env
    if updates_disabled(environ):
        return False
    override = environ.get("COVENANT_AUTO_UPDATE")
    if override is not None and override.strip():
        if _falsy(override):
            return False
        if _truthy(override):
            return True
    return bool(state.get("auto_update", False))


def check_interval_seconds(env: Mapping[str, str] | None = None) -> float:
    environ = os.environ if env is None else env
    raw = environ.get("COVENANT_UPDATE_INTERVAL_SECONDS")
    if raw:
        try:
            val = float(raw)
            if val >= 0:
                return val
        except ValueError:
            pass
    return float(DEFAULT_CHECK_INTERVAL)


def fetch_latest_version(url: str | None = None, timeout: float = HTTP_TIMEOUT_SECONDS) -> str | None:
    """Fetch the latest stable release version from PyPI, failing silently offline."""
    env_override = os.environ.get("COVENANT_UPDATE_URL")
    target = url or env_override or PYPI_URL
    if not env_override and url is None and not target.startswith("https://"):
        return None
    req = urllib.request.Request(
        target,
        headers={
            "Accept": "application/json",
            "User-Agent": f"{PACKAGE_NAME}/{__version__}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return select_latest_stable(payload)


def set_auto_update(enabled: bool, home: Path | None = None) -> dict[str, Any]:
    state = load_state(home)
    state["auto_update"] = bool(enabled)
    save_state(state, home)
    return state


def update_status_summary(
    current_version: str | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    *,
    method: str | None = None,
) -> dict[str, Any]:
    """Read-only summary of cached update status (zero network I/O)."""
    curr = current_version or __version__
    state = load_state(home)
    install_method = method or detect_install_method()
    pending = state.get("pending_notice")
    updated_from: str | None = None
    if (
        isinstance(pending, dict)
        and pending.get("kind") == "updated"
        and isinstance(pending.get("from_version"), str)
        and pending.get("to_version") == curr
    ):
        updated_from = pending["from_version"]
    return {
        "current": curr,
        "latest": state.get("latest_version"),
        "auto_update": auto_update_enabled(state, env) and install_method not in ("editable", "external"),
        "install_method": install_method,
        "updated_from": updated_from,
    }


def pop_cli_notice(
    current_version: str | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    *,
    method: str | None = None,
) -> str | None:
    """Return a single-line notice for stderr if one is pending, consuming it so it shows once."""
    if updates_disabled(env):
        return None
    curr = current_version or __version__
    install_method = method or detect_install_method()
    state = load_state(home)

    pending = state.get("pending_notice")
    if isinstance(pending, dict) and pending.get("kind") == "updated":
        from_ver = pending.get("from_version")
        to_ver = pending.get("to_version")
        state["pending_notice"] = None
        try:
            save_state(state, home)
        except OSError:
            pass
        if isinstance(from_ver, str) and isinstance(to_ver, str) and from_ver != to_ver:
            return (
                f"covenant: updated {from_ver} -> {to_ver} in the background "
                "(run `covenant update --auto off` to disable)"
            )

    if install_method == "editable":
        return None

    latest = state.get("latest_version")
    manual_only = install_method == "external" or not auto_update_enabled(state, env)
    if (
        isinstance(latest, str)
        and is_newer(latest, curr)
        and state.get("notified_available") != latest
        and manual_only
    ):
        state["notified_available"] = latest
        try:
            save_state(state, home)
        except OSError:
            pass
        if install_method == "external":
            return f"covenant: {latest} is available (you have {curr}) — upgrade with pipx or your package manager"
        return f"covenant: {latest} is available (you have {curr}) — run `covenant update` to upgrade"

    return None


def _wait_for_pid(pid: int | None, timeout: float = 5.0) -> None:
    """Wait briefly for a parent CLI process to exit (prevents Windows exe file-lock errors)."""
    if pid is None or pid <= 0 or pid == os.getpid():
        return
    deadline = time.monotonic() + timeout
    if sys.platform == "win32":
        kernel32 = getattr(ctypes, "windll", None)
        if kernel32 is not None:
            SYNCHRONIZE = 0x00100000
            handle = kernel32.kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
            if handle:
                try:
                    kernel32.kernel32.WaitForSingleObject(handle, int(timeout * 1000))
                finally:
                    kernel32.kernel32.CloseHandle(handle)
                return
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.05)


def perform_upgrade(
    current_version: str | None = None,
    *,
    target_version: str | None = None,
    home: Path | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    fetcher: Callable[[], str | None] | None = None,
    method: str | None = None,
) -> tuple[bool, str]:
    """Check and perform a foreground upgrade; returns (ok, human_message)."""
    curr = current_version or __version__
    install_method = method or detect_install_method()
    fetch = fetcher or fetch_latest_version
    latest = target_version or fetch()

    state = load_state(home)
    state["last_checked_at"] = time.time()
    if latest is None:
        state["last_error"] = "could not reach PyPI"
        try:
            save_state(state, home)
        except OSError:
            pass
        return False, "covenant: could not check for updates (offline or PyPI unreachable)."

    state["latest_version"] = latest
    if not is_newer(latest, curr):
        state["last_error"] = None
        state["pending_notice"] = None
        try:
            save_state(state, home)
        except OSError:
            pass
        return True, f"covenant {curr} is already up to date."

    cmd = upgrade_command(install_method)
    if cmd is None:
        state["last_error"] = f"manual upgrade required ({install_method})"
        try:
            save_state(state, home)
        except OSError:
            pass
        if install_method == "editable":
            return False, (
                f"covenant {latest} is available (you have {curr}), "
                "but this is an editable source checkout — run `git pull` to update."
            )
        return False, (
            f"covenant {latest} is available (you have {curr}), "
            "but this Python environment is externally managed — upgrade with pipx or your package manager."
        )

    run = runner or subprocess.run
    safe_cwd = home or covenant_home()
    safe_cwd.mkdir(parents=True, exist_ok=True)
    try:
        proc = run(
            cmd,
            cwd=str(safe_cwd),
            capture_output=True,
            text=True,
            timeout=UPGRADE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        state["last_error"] = str(exc)
        try:
            save_state(state, home)
        except OSError:
            pass
        return False, f"covenant: upgrade failed: {exc}"

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip().splitlines()[-1]
        state["last_error"] = detail
        try:
            save_state(state, home)
        except OSError:
            pass
        return False, f"covenant: upgrade command failed ({detail})."

    state["last_error"] = None
    state["pending_notice"] = None
    state["notified_available"] = None
    try:
        save_state(state, home)
    except OSError:
        pass
    return True, f"covenant: updated {curr} -> {latest}."


def run_background_update(
    *,
    wait_pid: int | None = None,
    current_version: str | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    fetcher: Callable[[], str | None] | None = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    method: str | None = None,
) -> int:
    """Detached background worker: check PyPI and silently upgrade if auto-update is enabled."""
    if updates_disabled(env):
        return 0
    _wait_for_pid(wait_pid)

    lock = acquire_lock(home)
    if lock is None:
        return 0
    try:
        curr = current_version or __version__
        now = time.time()

        fetch = fetcher or fetch_latest_version
        latest = fetch()
        if latest is None:
            state = load_state(home)
            state["last_checked_at"] = now
            state["last_error"] = "offline or PyPI unreachable"
            save_state(state, home)
            return 0

        state = load_state(home)
        state["last_checked_at"] = now
        state["latest_version"] = latest
        if not is_newer(latest, curr):
            state["last_error"] = None
            save_state(state, home)
            return 0

        install_method = method or detect_install_method()
        if not auto_update_enabled(state, env) or install_method in ("editable", "external"):
            state["last_error"] = None
            save_state(state, home)
            return 0

        cmd = upgrade_command(install_method)
        if cmd is None:
            save_state(state, home)
            return 0

        safe_cwd = home or covenant_home()
        safe_cwd.mkdir(parents=True, exist_ok=True)
        run = runner or subprocess.run
        try:
            proc = run(
                cmd,
                cwd=str(safe_cwd),
                capture_output=True,
                text=True,
                timeout=UPGRADE_TIMEOUT_SECONDS,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            fresh = load_state(home)
            fresh["last_checked_at"] = now
            fresh["latest_version"] = latest
            fresh["last_error"] = str(exc)
            save_state(fresh, home)
            return 0

        # Reload state right before saving so concurrent `covenant update --auto off` isn't lost.
        fresh = load_state(home)
        fresh["last_checked_at"] = now
        fresh["latest_version"] = latest
        if proc.returncode == 0:
            fresh["last_error"] = None
            fresh["notified_available"] = None
            fresh["pending_notice"] = {
                "kind": "updated",
                "from_version": curr,
                "to_version": latest,
                "updated_at": time.time(),
            }
        else:
            detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip().splitlines()[-1]
            fresh["last_error"] = detail
        save_state(fresh, home)
        return 0
    except OSError:
        return 0
    finally:
        release_lock(lock)


def maybe_spawn_background_check(
    command: str,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    method: str | None = None,
    spawner: Callable[..., Any] | None = None,
) -> bool:
    """Spawn the detached background update worker if `command` is eligible and the cache is stale."""
    if command not in INTERACTIVE_COMMANDS:
        return False
    if updates_disabled(env):
        return False
    install_method = method or detect_install_method()
    if install_method == "editable":
        return False

    state = load_state(home)
    interval = check_interval_seconds(env)
    if (time.time() - float(state.get("last_checked_at", 0.0))) < interval:
        return False

    safe_cwd = home or covenant_home()
    try:
        safe_cwd.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False

    cmd = [
        sys.executable,
        "-P",
        "-m",
        "covenant",
        "update",
        "--background",
        "--wait-pid",
        str(os.getpid()),
    ]
    spawn = spawner or subprocess.Popen
    kwargs: dict[str, Any] = {
        "cwd": str(safe_cwd),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        kwargs["start_new_session"] = True

    try:
        spawn(cmd, **kwargs)
    except OSError:
        return False
    return True
