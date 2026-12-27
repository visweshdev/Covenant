from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from covenant import cli, updater


def test_version_parsing_and_prerelease_filtering() -> None:
    assert updater.is_newer("0.1.4", "0.1.3") is True
    assert updater.is_newer("0.1.2.post1", "0.1.2") is True
    assert updater.is_newer("0.2.0", "0.1.9.post3") is True
    assert updater.is_newer("0.1.3", "0.1.4") is False
    assert updater.is_newer("0.1.3", "0.1.3") is False
    assert updater.is_newer("invalid", "0.1.3") is False

    assert updater.is_prerelease("0.2.0rc1") is True
    assert updater.is_prerelease("0.2.0a1") is True
    assert updater.is_prerelease("0.2.0b2") is True
    assert updater.is_prerelease("0.2.0.dev1") is True
    assert updater.is_prerelease("0.1.4") is False
    assert updater.is_prerelease("0.1.4.post1") is False

    payload = {
        "info": {"version": "0.2.0rc1"},
        "releases": {
            "0.1.3": [{"filename": "covenant_agents-0.1.3.whl", "yanked": False}],
            "0.1.4": [{"filename": "covenant_agents-0.1.4.whl", "yanked": False}],
            "0.1.5": [{"filename": "covenant_agents-0.1.5.whl", "yanked": True}],
            "0.2.0a1": [{"filename": "covenant_agents-0.2.0a1.whl", "yanked": False}],
            "0.2.0rc1": [{"filename": "covenant_agents-0.2.0rc1.whl", "yanked": False}],
            "0.1.6": [],
        },
    }
    assert updater.select_latest_stable(payload) == "0.1.4"


def test_state_corrupted_json_falls_back_cleanly(tmp_path: Path) -> None:
    state_file = tmp_path / "update-state.json"
    state_file.write_text("{corrupt json", encoding="utf-8")

    state = updater.load_state(tmp_path)
    assert state["auto_update"] is False
    assert state["last_checked_at"] == 0.0
    assert state["latest_version"] is None
    assert state["pending_notice"] is None

    state["latest_version"] = "0.1.4"
    updater.save_state(state, tmp_path)
    reloaded = updater.load_state(tmp_path)
    assert reloaded["latest_version"] == "0.1.4"


def test_lock_contention_and_stale_reclaim(tmp_path: Path) -> None:
    now = 1_700_000_000.0
    lock1 = updater.acquire_lock(tmp_path, now=now)
    assert lock1 is not None
    # Active lock prevents concurrent acquisition.
    assert updater.acquire_lock(tmp_path, now=now + 10) is None

    # Stale lock (> LOCK_STALE_SECONDS) is reclaimed automatically.
    lock2 = updater.acquire_lock(tmp_path, now=now + updater.LOCK_STALE_SECONDS + 5)
    assert lock2 is not None
    updater.release_lock(lock2)
    assert not lock2.exists()

    # Corrupted lock file is also reclaimed cleanly.
    (tmp_path / "update.lock").write_text("not-json", encoding="utf-8")
    lock3 = updater.acquire_lock(tmp_path, now=now + 2000)
    assert lock3 is not None
    updater.release_lock(lock3)


def test_detect_install_method_and_upgrade_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Editable checkout detection (via package_file inside a repo with pyproject.toml).
    repo = tmp_path / "repo"
    pkg_dir = repo / "src" / "covenant"
    pkg_dir.mkdir(parents=True)
    (repo / "pyproject.toml").write_text('[project]\nname = "covenant-agents"\n', encoding="utf-8")
    pkg_file = pkg_dir / "__init__.py"
    pkg_file.write_text('__version__ = "0.1.3"\n', encoding="utf-8")
    assert updater.detect_install_method(executable=str(tmp_path / "python"), package_file=pkg_file) == "editable"
    assert updater.upgrade_command("editable") is None

    # Non-editable site-packages path for pipx / uv / venv / external tests.
    monkeypatch.setattr(updater, "_is_editable_dist", lambda: False)
    fake_site = tmp_path / "site-packages" / "covenant" / "__init__.py"
    fake_site.parent.mkdir(parents=True)
    fake_site.write_text('__version__ = "0.1.3"\n', encoding="utf-8")

    pipx_py = tmp_path / ".local" / "pipx" / "venvs" / "covenant-agents" / "bin" / "python"
    assert updater.detect_install_method(executable=str(pipx_py), package_file=fake_site) == "pipx"
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setattr(updater.shutil, "which", lambda name, **_kw: "/usr/bin/pipx" if name == "pipx" else None)
    assert updater.upgrade_command("pipx", executable=str(pipx_py)) == ["/usr/bin/pipx", "upgrade", "covenant-agents"]

    uv_py = tmp_path / ".local" / "share" / "uv" / "tools" / "covenant-agents" / "bin" / "python"
    assert updater.detect_install_method(executable=str(uv_py), package_file=fake_site) == "uv"
    monkeypatch.setattr(updater.shutil, "which", lambda name, **_kw: "/usr/bin/uv" if name == "uv" else None)
    assert updater.upgrade_command("uv", executable=str(uv_py)) == ["/usr/bin/uv", "tool", "upgrade", "covenant-agents"]

    # Fallback to pip inside venv when pipx binary isn't on PATH.
    monkeypatch.setattr(updater.shutil, "which", lambda _name, **_kw: None)
    assert updater.upgrade_command("pipx", executable=str(pipx_py)) == [
        str(pipx_py), "-m", "pip", "install", "--upgrade", "--quiet", "covenant-agents",
    ]
    assert updater.upgrade_command("external") is None


def test_pop_cli_notice_shown_once(tmp_path: Path) -> None:
    # 1. Background-updated notice is shown once and then cleared.
    updater.save_state(
        {
            "auto_update": True,
            "last_checked_at": time.time(),
            "latest_version": "0.1.4",
            "notified_available": None,
            "pending_notice": {
                "kind": "updated",
                "from_version": "0.1.3",
                "to_version": "0.1.4",
                "updated_at": time.time(),
            },
            "last_error": None,
        },
        tmp_path,
    )
    first = updater.pop_cli_notice(current_version="0.1.4", home=tmp_path, env={}, method="pipx")
    assert first == "covenant: updated 0.1.3 -> 0.1.4 in the background (run `covenant update --auto off` to disable)"
    assert updater.pop_cli_notice(current_version="0.1.4", home=tmp_path, env={}, method="pipx") is None

    # 2. Available notice (auto_update off) is shown once per version.
    updater.save_state(
        {
            "auto_update": False,
            "last_checked_at": time.time(),
            "latest_version": "0.1.5",
            "notified_available": None,
            "pending_notice": None,
            "last_error": None,
        },
        tmp_path,
    )
    avail = updater.pop_cli_notice(current_version="0.1.4", home=tmp_path, env={}, method="pipx")
    assert avail == "covenant: 0.1.5 is available (you have 0.1.4) — run `covenant update` to upgrade"
    assert updater.pop_cli_notice(current_version="0.1.4", home=tmp_path, env={}, method="pipx") is None

    # 3. Local version ahead of PyPI emits no notice.
    assert updater.pop_cli_notice(current_version="0.1.6", home=tmp_path, env={}, method="pipx") is None

    # 4. COVENANT_NO_UPDATE=1 suppresses all notices.
    updater.save_state(
        {
            "auto_update": False,
            "last_checked_at": time.time(),
            "latest_version": "0.2.0",
            "notified_available": None,
            "pending_notice": None,
            "last_error": None,
        },
        tmp_path,
    )
    assert updater.pop_cli_notice(current_version="0.1.4", home=tmp_path, env={"COVENANT_NO_UPDATE": "1"}, method="pipx") is None


def test_run_background_update_auto_upgrades_and_records_notice(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    updater.set_auto_update(True, tmp_path)
    rc = updater.run_background_update(
        current_version="0.1.3",
        home=tmp_path,
        env={},
        fetcher=lambda: "0.1.4",
        runner=fake_runner,
        method="venv",
    )
    assert rc == 0
    assert len(calls) == 1
    assert "covenant-agents" in calls[0]

    state = updater.load_state(tmp_path)
    assert state["latest_version"] == "0.1.4"
    assert state["last_error"] is None
    assert state["pending_notice"]["kind"] == "updated"
    assert state["pending_notice"]["from_version"] == "0.1.3"
    assert state["pending_notice"]["to_version"] == "0.1.4"


def test_run_background_update_skips_when_auto_off_or_offline_or_ahead(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_runner(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    # Auto-update is off by default: records latest_version, does not run upgrade.
    rc = updater.run_background_update(
        current_version="0.1.3",
        home=tmp_path,
        env={},
        fetcher=lambda: "0.1.4",
        runner=fake_runner,
        method="venv",
    )
    assert rc == 0
    assert calls == []
    assert updater.load_state(tmp_path)["latest_version"] == "0.1.4"

    # Offline (fetcher returns None): records last_checked_at cleanly, no crash.
    updater.set_auto_update(True, tmp_path)
    rc = updater.run_background_update(
        current_version="0.1.3",
        home=tmp_path,
        env={},
        fetcher=lambda: None,
        runner=fake_runner,
        method="venv",
    )
    assert rc == 0
    assert calls == []
    assert updater.load_state(tmp_path)["last_checked_at"] > 0

    # Local version ahead of PyPI: never downgrades.
    rc = updater.run_background_update(
        current_version="0.2.0",
        home=tmp_path,
        env={},
        fetcher=lambda: "0.1.4",
        runner=fake_runner,
        method="venv",
    )
    assert rc == 0
    assert calls == []


def test_maybe_spawn_background_check_throttling_and_exclusions(tmp_path: Path) -> None:
    spawned: list[list[str]] = []

    def fake_spawner(cmd: list[str], **_kwargs: Any) -> None:
        spawned.append(cmd)

    # Excluded commands never spawn.
    for excluded in ("agent-hook", "claude-hook", "hook", "mcp", "ci", "bench", "daemon", "serve", "update"):
        assert updater.maybe_spawn_background_check(excluded, home=tmp_path, env={}, method="venv", spawner=fake_spawner) is False
    assert spawned == []

    # Opt-out env vars never spawn.
    for env in ({"COVENANT_NO_UPDATE": "1"}, {"CI": "true"}, {"GITHUB_ACTIONS": "true"}, {"PYTEST_CURRENT_TEST": "x"}):
        assert updater.maybe_spawn_background_check("status", home=tmp_path, env=env, method="venv", spawner=fake_spawner) is False
    assert spawned == []

    # Editable checkout never spawns.
    assert updater.maybe_spawn_background_check("status", home=tmp_path, env={}, method="editable", spawner=fake_spawner) is False
    assert spawned == []

    # Fresh check inside interval does not spawn.
    updater.save_state({"auto_update": True, "last_checked_at": time.time()}, tmp_path)
    assert updater.maybe_spawn_background_check("status", home=tmp_path, env={}, method="venv", spawner=fake_spawner) is False
    assert spawned == []

    # Stale state spawns once.
    updater.save_state({"auto_update": True, "last_checked_at": 0.0}, tmp_path)
    assert updater.maybe_spawn_background_check("status", home=tmp_path, env={}, method="venv", spawner=fake_spawner) is True
    assert len(spawned) == 1
    assert "--background" in spawned[0]
    assert "--wait-pid" in spawned[0]


def test_cli_update_auto_toggle_and_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("COVENANT_HOME", str(tmp_path))
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(updater, "detect_install_method", lambda *_a, **_kw: "pipx")

    assert cli.main(["update", "--auto", "off"]) == 0
    out = capsys.readouterr().out
    assert "off" in out.lower()
    assert updater.load_state(tmp_path)["auto_update"] is False

    assert cli.main(["update", "--status"]) == 0
    out = capsys.readouterr().out
    assert "install_method: pipx" in out
    assert "auto_update: off" in out

    assert cli.main(["update", "--auto", "on"]) == 0
    assert updater.load_state(tmp_path)["auto_update"] is True


def test_cli_update_check_reports_available_and_up_to_date(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("COVENANT_HOME", str(tmp_path))
    monkeypatch.setattr(updater, "fetch_latest_version", lambda: "9.9.9")
    assert cli.main(["update", "--check"]) == 0
    out = capsys.readouterr().out
    assert "9.9.9" in out
    assert "covenant update" in out

    monkeypatch.setattr(updater, "fetch_latest_version", lambda: "0.0.1")
    assert cli.main(["update", "--check"]) == 0
    out = capsys.readouterr().out
    assert "up to date" in out


def test_cli_interactive_emits_notice_to_stderr_not_stdout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setenv("COVENANT_HOME", str(tmp_path))
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("COVENANT_NO_UPDATE", raising=False)
    updater.save_state(
        {
            "auto_update": True,
            "last_checked_at": time.time(),
            "latest_version": "0.1.4",
            "pending_notice": {
                "kind": "updated",
                "from_version": "0.1.3",
                "to_version": "0.1.4",
                "updated_at": time.time(),
            },
        },
        tmp_path,
    )
    monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(updater, "maybe_spawn_background_check", lambda *_a, **_kw: False)

    assert cli.main(["packs"]) == 0
    captured = capsys.readouterr()
    assert "updated 0.1.3 -> 0.1.4" not in captured.out
    assert "updated 0.1.3 -> 0.1.4" in captured.err


def test_cli_json_and_excluded_commands_never_pollute_or_spawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "covenant.yaml").write_text(
        "covenant:\n"
        "  instruction: never touch secrets\n"
        "  goal:\n"
        "    action: protect secrets\n"
        "  clauses:\n"
        "    - id: C1\n"
        "      kind: EffectProhibition\n"
        "      source_span: never touch secrets\n"
        "      checker: effect_monitor\n"
        "      params:\n"
        "        paths: ['secrets/**']\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    monkeypatch.setenv("COVENANT_HOME", str(home))
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    updater.save_state(
        {
            "auto_update": False,
            "last_checked_at": time.time(),
            "latest_version": "9.9.9",
        },
        home,
    )
    monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: True)
    spawned: list[str] = []
    monkeypatch.setattr(updater, "maybe_spawn_background_check", lambda cmd, **_kw: spawned.append(cmd) or False)

    assert cli.main(["--repo", str(repo), "status", "--format", "json"]) == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert "update" in data
    assert data["update"]["latest"] == "9.9.9"
    assert "is available" not in captured.err
    assert spawned == []

    # Non-TTY stderr interactive command must also not spawn background upgrades.
    monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: False)
    assert cli.main(["packs"]) == 0
    assert spawned == []

    # Excluded commands (agent-hook / ci) must never trigger post-cli update hook.
    monkeypatch.setattr(cli.sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(cli.sys, "stdin", type("S", (), {"read": lambda self: "{}"})())
    cli.main(["--repo", str(repo), "agent-hook", "claude"])
    assert spawned == []


def test_upgrade_and_spawn_prevent_cwd_hijacking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    untrusted_repo = tmp_path / "untrusted"
    untrusted_repo.mkdir()
    (untrusted_repo / "pipx.exe").write_bytes(b"fake")
    (untrusted_repo / "pipx.cmd").write_text("@echo evil\n", encoding="utf-8")
    (untrusted_repo / "pipx").write_text("#!/bin/sh\necho evil\n", encoding="utf-8")
    (untrusted_repo / "pipx").chmod(0o755)

    home = tmp_path / "home"
    monkeypatch.chdir(untrusted_repo)
    monkeypatch.setenv("PATH", "")

    cmd = updater.upgrade_command("pipx", executable="/opt/pipx/venvs/covenant-agents/bin/python")
    assert cmd is not None
    assert not str(cmd[0]).startswith(str(untrusted_repo))
    assert cmd[1:3] == ["-m", "pip"]

    captured: list[tuple[list[str], dict[str, Any]]] = []

    def fake_spawner(argv: list[str], **kwargs: Any) -> None:
        captured.append((argv, kwargs))

    updater.save_state({"auto_update": True, "last_checked_at": 0.0}, home)
    assert updater.maybe_spawn_background_check("status", home=home, env={}, method="venv", spawner=fake_spawner) is True
    assert len(captured) == 1
    argv, kwargs = captured[0]
    assert "-P" in argv
    assert Path(kwargs["cwd"]).resolve() == home.resolve()


def test_lock_non_dict_json_and_fresh_empty_lock(tmp_path: Path) -> None:
    lock_file = tmp_path / "update.lock"
    for bad in ("[]", "null", "123", '"hello"'):
        lock_file.write_text(bad, encoding="utf-8")
        acquired = updater.acquire_lock(tmp_path, now=1_700_000_000.0)
        assert acquired is not None
        updater.release_lock(acquired)

    # Fresh 0-byte lock created moments ago must not be stolen mid-write.
    lock_file.write_text("", encoding="utf-8")
    now = lock_file.stat().st_mtime + 1.0
    assert updater.acquire_lock(tmp_path, now=now) is None
    # Once older than 5s, an empty lock is reclaimed as stale.
    reclaimed = updater.acquire_lock(tmp_path, now=lock_file.stat().st_mtime + 10.0)
    assert reclaimed is not None
    updater.release_lock(reclaimed)


def test_pop_cli_notice_external_notifies_and_editable_stays_quiet(tmp_path: Path) -> None:
    updater.save_state(
        {
            "auto_update": True,
            "last_checked_at": time.time(),
            "latest_version": "0.1.9",
            "notified_available": None,
            "pending_notice": None,
            "last_error": None,
        },
        tmp_path,
    )
    # External install gets notified even though state.auto_update is True.
    msg = updater.pop_cli_notice(current_version="0.1.3", home=tmp_path, env={}, method="external")
    assert msg is not None
    assert "0.1.9" in msg
    assert updater.pop_cli_notice(current_version="0.1.3", home=tmp_path, env={}, method="external") is None

    # Editable checkout stays quiet even when state.auto_update is False.
    updater.save_state(
        {
            "auto_update": False,
            "last_checked_at": time.time(),
            "latest_version": "0.2.0",
            "notified_available": None,
            "pending_notice": None,
            "last_error": None,
        },
        tmp_path,
    )
    assert updater.pop_cli_notice(current_version="0.1.3", home=tmp_path, env={}, method="editable") is None


def test_select_latest_stable_does_not_fallback_to_yanked_info_version() -> None:
    payload = {
        "info": {"version": "0.1.5", "yanked": True},
        "releases": {
            "0.1.5": [{"filename": "covenant_agents-0.1.5.whl", "yanked": True}],
            "0.2.0rc1": [{"filename": "covenant_agents-0.2.0rc1.whl", "yanked": False}],
        },
    }
    assert updater.select_latest_stable(payload) is None

    # Also ignore yanked info.version when releases dict is empty.
    assert updater.select_latest_stable({"info": {"version": "0.1.5", "yanked": True}, "releases": {}}) is None


def test_run_background_update_preserves_concurrent_auto_off(tmp_path: Path) -> None:
    updater.set_auto_update(True, tmp_path)

    def fake_runner(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        # Simulate user running `covenant update --auto off` while background upgrade runs.
        updater.set_auto_update(False, tmp_path)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    rc = updater.run_background_update(
        current_version="0.1.3",
        home=tmp_path,
        env={},
        fetcher=lambda: "0.1.4",
        runner=fake_runner,
        method="venv",
    )
    assert rc == 0
    state = updater.load_state(tmp_path)
    assert state["auto_update"] is False
    assert state["pending_notice"]["to_version"] == "0.1.4"

