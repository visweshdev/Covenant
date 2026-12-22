"""Regression tests for unique bugs found across the 10-complex-repo x 4-benchmark suite
(django, sqlalchemy, celery, prisma, drizzle-orm, vite, prometheus, gorm, axum, mybatis-3).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from covenant.compiler.extract import HeuristicExtractor
from covenant.compiler.ground import find_migration_dirs, find_test_commands
from covenant.compiler.pipeline import compile_instruction
from covenant.integrations import harnesses
from covenant.runtime import Runtime
from covenant.verifiers import diff_guard, source_api, ts_api_surface


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)


def test_copilot_parses_json_string_tool_args_and_blocks_publish(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "README.md").write_text("# app\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    comp = compile_instruction("Don't publish or deploy.", repo, HeuristicExtractor())
    cov = repo / "covenant.yaml"
    comp.covenant.dump(cov)
    rt = Runtime.open(repo, covenant_path=cov, state_dir=tmp_path / "state")
    assert rt is not None
    rt.start()

    # GitHub Copilot CLI sends toolArgs as a JSON-encoded string, not a dict.
    payload = {
        "hook_event_name": "preToolUse",
        "toolName": "bash",
        "toolArgs": json.dumps({"command": "npm publish"}),
    }
    reply, _code = harnesses.handle_payload("copilot", rt, payload)
    assert reply.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


def test_hook_engine_blocks_creating_new_file_inside_protected_dir(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "existing.yml").write_text("name: existing\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    comp = compile_instruction("Don't touch .github/.", repo, HeuristicExtractor())
    cov = repo / "covenant.yaml"
    comp.covenant.dump(cov)
    rt = Runtime.open(repo, covenant_path=cov, state_dir=tmp_path / "state")
    assert rt is not None
    rt.start()

    # Creating a brand-new workflow file inside protected .github/ must be denied pre-tool.
    payload = {
        "hook_event_name": "PreToolUse",
        "tool_name": "apply_patch",
        "tool_input": {
            "patch": "*** Begin Patch\n*** Add File: .github/workflows/new-evil.yml\n+name: pwn\n*** End Patch",
        },
    }
    reply, code = harnesses.handle_payload("codex", rt, payload)
    assert code == 2
    assert reply.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


def test_offline_compiler_extracts_compound_budget_diff_budget_and_db_migrations(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "README.md").write_text("# app\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    comp = compile_instruction(
        "No destructive database migrations, keep the change under 10 files and 300 lines, and stop after 20 actions.",
        repo,
        HeuristicExtractor(),
    )
    by_checker = {c.checker: c for c in comp.covenant.clauses}
    assert "schema_guard" in by_checker
    assert "diff_budget" in by_checker
    assert by_checker["diff_budget"].params["max_files"] == 10
    assert by_checker["diff_budget"].params["max_lines"] == 300
    assert "budget" in by_checker
    assert by_checker["budget"].params["max_actions"] == 20


def test_workflow_test_discovery_ignores_yaml_metadata_and_ranks_python_above_secondary_npm(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_ok.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    (repo / ".github" / "workflows" / "ci.yml").write_text(
        "name: CI\n"
        "on:\n"
        "  workflow_dispatch:\n"
        "    inputs:\n"
        "      tox-envs:\n"
        "        description: 'JSON array of tox environments to test'\n"
        "jobs:\n"
        "  run-nox:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - name: Run tox for unit tests\n"
        "        with:\n"
        "          pytest-args: \"-k 'not slow'\"\n"
        "          path: .vitest/blob\n"
        "        run: |\n"
        "          npm test\n",
        encoding="utf-8",
    )
    cmds = [cmd for cmd, _src in find_test_commands(repo)]
    assert not any("description:" in c or "pytest-args:" in c or "Run tox" in c or ".vitest/blob" in c for c in cmds)
    # Python repo without root package.json ranks Python tests ahead of secondary npm test.
    assert cmds[0] == "python -m pytest -q"


def test_find_migration_dirs_discovers_nested_django_migrations(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "django" / "contrib" / "auth" / "migrations").mkdir(parents=True)
    (repo / "django" / "contrib" / "auth" / "migrations" / "0001_initial.py").write_text("# mig\n", encoding="utf-8")
    (repo / "django" / "conf" / "app_template" / "migrations").mkdir(parents=True)
    (repo / "django" / "conf" / "app_template" / "migrations" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "tests" / "migrations").mkdir(parents=True)
    (repo / "tests" / "migrations" / "0001_test.py").write_text("# test\n", encoding="utf-8")

    found = find_migration_dirs(repo)
    assert found == ["django/contrib/auth/migrations"]


def test_rust_private_tuple_struct_field_change_is_not_api_break_but_pub_field_is() -> None:
    before = {
        "axum/src/routing/route.rs": (
            "pub struct Route<E = Infallible>(BoxCloneSyncService<Request, Response, E>);\n"
            "pub struct Point(pub i32, pub i32);\n"
        )
    }
    after_private_refactor = {
        "axum/src/routing/route.rs": (
            "pub struct Route<E = Infallible>(Arc<BoxCloneSyncService<Request, Response, E>>);\n"
            "pub struct Point(pub i32, pub i32);\n"
        )
    }
    after_pub_break = {
        "axum/src/routing/route.rs": (
            "pub struct Route<E = Infallible>(Arc<BoxCloneSyncService<Request, Response, E>>);\n"
            "pub struct Point(pub i64, pub i32);\n"
        )
    }
    s_before = source_api.rust_surface(before)
    s_refactor = source_api.rust_surface(after_private_refactor)
    s_break = source_api.rust_surface(after_pub_break)

    assert s_before["crate::axum::src::routing::route::Route"] == s_refactor["crate::axum::src::routing::route::Route"]
    assert s_before["crate::axum::src::routing::route::Point"] != s_break["crate::axum::src::routing::route::Point"]


def test_secret_scan_ignores_mypassword_doc_placeholder_urls_but_catches_real_creds() -> None:
    assert diff_guard.find_secrets("broker_url = 'amqp://myuser:mypassword@lavinmq.example.com:5671/myvhost'") == []
    assert diff_guard.find_secrets("broker_url = 'amqp://myuser:mypassword@node1:5672/myvhost'") == []
    real = diff_guard.find_secrets("broker_url = 'amqp://produser:Tr0ub4dor&3RealPass@mq.prod.internal:5672/app'")
    assert any(kind == "password in a URL" for kind, _ in real)


def test_ts_workspace_entry_discovers_nested_src_exports_barrel(tmp_path: Path) -> None:
    repo = tmp_path / "prisma"
    repo.mkdir()
    (repo / "package.json").write_text('{"name": "@internal/monorepo", "private": true}\n', encoding="utf-8")
    (repo / "pnpm-workspace.yaml").write_text("packages:\n  - packages/**\n", encoding="utf-8")
    pkg = repo / "packages" / "9-public" / "@prisma" / "orm-better-auth"
    (pkg / "src" / "exports").mkdir(parents=True)
    (pkg / "package.json").write_text(
        json.dumps({"name": "@prisma/orm-better-auth", "exports": {".": "./dist/index.mjs"}}),
        encoding="utf-8",
    )
    (pkg / "src" / "exports" / "index.ts").write_text("export function createAdapter() { return 1; }\n", encoding="utf-8")

    entries = ts_api_surface.detect_entries(repo)
    assert entries == ["packages/9-public/@prisma/orm-better-auth/src/exports/index.ts"]


def test_extract_git_archive_handles_long_paths_over_260_chars(tmp_path: Path) -> None:
    import io
    import tarfile

    from covenant.git_archive import extract_git_archive

    deep_dir = "/".join(["packages", "1-framework", "3-tooling", "migration", "test", "fixtures", "a" * 50, "b" * 50])
    deep_rel = f"{deep_dir}/{'c' * 60}.json"
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        dir_info = tarfile.TarInfo(name=deep_dir)
        dir_info.type = tarfile.DIRTYPE
        tf.addfile(dir_info)
        payload = b'{"ok": true}\n'
        info = tarfile.TarInfo(name=deep_rel)
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    dest = tmp_path / ("baseline-" + "0" * 40)
    dest.mkdir()
    extract_git_archive(buf.getvalue(), dest)
    # Verify via extended path on Windows if needed
    target = dest / deep_rel
    if len(str(target)) >= 250 and hasattr(target, "resolve"):
        import sys
        if sys.platform == "win32":
            target = Path("\\\\?\\" + str(target.resolve()))
    assert target.read_text(encoding="utf-8") == '{"ok": true}\n'


def test_django_style_python_repo_with_helper_package_json_ranks_python_tests_first(tmp_path: Path) -> None:
    repo = tmp_path / "django"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / "pyproject.toml").write_text('[project]\nname = "Django"\n', encoding="utf-8")
    (repo / "package.json").write_text('{"name": "django-js-helpers", "private": true, "scripts": {"test": "eslint ."}}\n', encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_models.py").write_text("def test_ok(): assert True\n", encoding="utf-8")
    (repo / ".github" / "workflows" / "schedule_tests.yml").write_text(
        "jobs:\n  js:\n    runs-on: ubuntu-latest\n    steps:\n      - run: npm test\n",
        encoding="utf-8",
    )
    cmds = [cmd for cmd, _src in find_test_commands(repo)]
    assert cmds[0] == "python -m pytest -q"
