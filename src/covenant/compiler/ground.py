"""Grounding: resolve abstract terms ("public API", "user data", "tests") against the repo.

Everything here is deterministic and reads files only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ..verifiers import source_api, ts_api_surface

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", ".tox", ".mypy_cache",
             ".pytest_cache", "site-packages", ".next", "coverage", ".covenant"}
NOT_PACKAGES = {"tests", "test", "testing", "docs", "doc", "docs_src", "examples", "example", "scripts", "benchmarks",
                "migrations", "alembic", "packaging", "tools", "tasks", "vendor", "contrib", "dummyserver"}
DATA_DIRS = ["data", "storage", "uploads", "user_data", "userdata", "var", "db", "instance", "media"]
DB_SUFFIXES = (".db", ".sqlite", ".sqlite3")
MIGRATION_DIRS = ["alembic/versions", "migrations", "prisma/migrations", "db/migrate", "db/migrations"]
TEST_RUNNERS = re.compile(
    r"\b(pytest|py\.test|python -m pytest|(?:tox|nox)(?!\.)|npm (run )?test|yarn test|pnpm (run )?test|npx (jest|vitest)|jest|vitest|"
    r"go test|cargo test|make test|bun test)\b"
)


@dataclass
class PythonPackage:
    name: str
    root: str  # "" or "src"


@dataclass
class RepoFacts:
    root: Path
    python_packages: list[PythonPackage] = field(default_factory=list)
    ts_entries: list[str] = field(default_factory=list)
    data_paths: list[str] = field(default_factory=list)
    db_tables: list[str] = field(default_factory=list)
    db_files: list[str] = field(default_factory=list)  # SQLite files, guarded row by row
    source_language: str | None = None  # go, rust or java, checked from source
    test_commands: list[tuple[str, str]] = field(default_factory=list)  # (command, where it was found)
    migration_dirs: list[str] = field(default_factory=list)

    def summary(self) -> str:
        lines = [f"Repository facts for {self.root.name}:"]
        pkgs = ", ".join(f"{p.root + '/' if p.root else ''}{p.name}" for p in self.python_packages) or "none"
        lines.append(f"- Python packages: {pkgs}")
        lines.append(f"- TypeScript entry files: {', '.join(self.ts_entries) or 'none'}")
        if self.source_language:
            lines.append(f"- {self.source_language.capitalize()} project (public API read from source)")
        lines.append(f"- User data locations: {', '.join(self.data_paths) or 'none found'}")
        lines.append(f"- Database tables: {', '.join(self.db_tables) or 'none found'}")
        lines.append(f"- SQLite files: {', '.join(self.db_files) or 'none found'}")
        tests = "; ".join(f"`{c}` (from {s})" for c, s in self.test_commands) or "none found"
        lines.append(f"- Test commands: {tests}")
        lines.append(f"- Migration folders: {', '.join(self.migration_dirs) or 'none'}")
        return "\n".join(lines)


def _walk(root: Path, max_depth: int = 4):
    root_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".covenant")]
        if len(Path(dirpath).parts) - root_depth >= max_depth:
            dirnames[:] = []
        yield Path(dirpath), filenames


def _declared_python_name(root: Path) -> str | None:
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            name = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {}).get("name")
            if isinstance(name, str) and name.strip():
                return re.sub(r"[-_.]+", "_", name.strip()).lower()
        except (tomllib.TOMLDecodeError, OSError):
            pass
    return None


def _looks_like_test_dir(path: Path) -> bool:
    """Short test directories such as kombu's `t/` contain unit/ or test_*.py rather than library modules."""
    if path.name != "t":
        return False
    return (path / "unit").is_dir() or any(path.glob("test_*.py"))


def find_python_packages(root: Path) -> list[PythonPackage]:
    declared = _declared_python_name(root)

    def scan(base: Path, prefix: str) -> list[PythonPackage]:
        if not base.is_dir():
            return []
        found = []
        for child in sorted(base.iterdir()):
            if not (child.is_dir() and (child / "__init__.py").is_file()):
                continue
            if child.name.startswith((".", "_")) or _looks_like_test_dir(child):
                continue
            if child.name in NOT_PACKAGES and child.name.lower() != declared:
                continue
            found.append(PythonPackage(child.name, prefix))
        return found

    # Standard src-layout projects keep their public package(s) in src/, not alongside root test helpers.
    src_pkgs = scan(root / "src", "src")
    if src_pkgs:
        return src_pkgs
    root_pkgs = scan(root, "")
    if root_pkgs:
        return root_pkgs
    return scan(root / "lib", "lib")


def find_ts_entries(root: Path) -> list[str]:
    if not (root / "package.json").is_file() and not (root / "tsconfig.json").is_file():
        return []
    try:
        return ts_api_surface.detect_entries(root)
    except Exception:  # noqa: BLE001 — unreadable/malformed TS config falls back to no TS entries
        return []


def find_data_paths(root: Path, packages: list[PythonPackage]) -> list[str]:
    paths = [f"{d}/**" for d in DATA_DIRS if (root / d).is_dir()]
    for dirpath, filenames in _walk(root, max_depth=3):
        for name in filenames:
            if name.endswith(DB_SUFFIXES):
                rel = (dirpath / name).relative_to(root).as_posix()
                if not any(rel.startswith(p[:-3] + "/") for p in paths):
                    paths.append(rel)
    for pkg in packages:
        home = Path.home() / f".{pkg.name}"
        if home.is_dir():
            paths.append(f"~/.{pkg.name}/**")
    return paths


def is_sqlite(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            head = f.read(16)
    except OSError:
        return False
    return head in (b"", b"SQLite format 3\x00")


def find_db_files(root: Path) -> list[str]:
    found = []
    for dirpath, filenames in _walk(root, max_depth=3):
        for name in filenames:
            path = dirpath / name
            if name.endswith(DB_SUFFIXES) and is_sqlite(path):
                found.append(path.relative_to(root).as_posix())
    return sorted(found)


def find_db_tables(root: Path) -> list[str]:
    tables: list[str] = []
    patterns = [
        (".py", re.compile(r"__tablename__\s*=\s*[\"'](\w+)[\"']")),
        (".prisma", re.compile(r"^\s*model\s+(\w+)\s*\{", re.MULTILINE)),
        (".sql", re.compile(r"create\s+table\s+(?:if\s+not\s+exists\s+)?[\"`]?(\w+)", re.IGNORECASE)),
    ]
    for dirpath, filenames in _walk(root):
        for name in filenames:
            for suffix, pattern in patterns:
                if name.endswith(suffix):
                    try:
                        text = (dirpath / name).read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        continue
                    tables += pattern.findall(text)
    return list(dict.fromkeys(tables))


def _strip_outer_quotes(cmd: str) -> str:
    cmd = cmd.lstrip("|> ").strip()
    if len(cmd) >= 2 and cmd[0] == cmd[-1] and cmd[0] in ("'", '"'):
        cmd = cmd[1:-1].strip()
    return cmd


_UNRESOLVED_SHELL_VAR = re.compile(r"\$(?:\{?[A-Za-z_]\w*\}?)")
_NON_RUN_FLAGS = re.compile(r"--(?:list(?:-sessions)?|version|help)\b")
_SIDE_WORKFLOW = re.compile(r"(?:bench|lint|style|doc|downstream|release|publish|label|triage|backport)", re.IGNORECASE)
_SUBSET_PYTEST = re.compile(r"\bpytest\b.*\btests/[\w./-]+")


_JS_TEST_CMD = re.compile(r"^(?:npm|yarn|pnpm|bun|npx)\s+", re.IGNORECASE)


def _workflow_run_commands(text: str) -> list[str]:
    """Extract executable shell lines from GitHub Actions `jobs.*.steps[*].run` blocks only."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return []
    if not isinstance(doc, dict):
        return []
    step_lists: list[list[object]] = []
    if isinstance(doc.get("steps"), list):
        step_lists.append(doc["steps"])
    jobs = doc.get("jobs")
    if isinstance(jobs, dict):
        for job in jobs.values():
            if isinstance(job, dict) and isinstance(job.get("steps"), list):
                step_lists.append(job["steps"])
    commands: list[str] = []
    for steps in step_lists:
        for step in steps:
            if not isinstance(step, dict):
                continue
            run_block = step.get("run")
            if not isinstance(run_block, str):
                continue
            # Join explicit shell line continuations (`\` at end of line) before scanning.
            joined = re.sub(r"\\\r?\n\s*", " ", run_block)
            for raw_line in joined.splitlines():
                cmd = _strip_outer_quotes(raw_line.strip())
                if cmd:
                    commands.append(cmd)
    return commands


def find_migration_dirs(root: Path) -> list[str]:
    """Find top-level migration folders, falling back to nested Django/app `*/migrations` folders."""
    direct = [d for d in MIGRATION_DIRS if (root / d).is_dir()]
    if direct:
        return direct
    nested: list[str] = []
    skip_parts = {"tests", "test", "testing", "examples", "example", "fixtures", "app_template", "docs"}
    for dirpath, _filenames in _walk(root, max_depth=4):
        if dirpath.name != "migrations":
            continue
        rel = dirpath.relative_to(root)
        if any(part in skip_parts for part in rel.parts[:-1]):
            continue
        # Only count migration dirs that actually contain migration files (.py or .sql), not empty templates.
        if any(f.suffix in (".py", ".sql") and f.name != "__init__.py" for f in dirpath.iterdir() if f.is_file()):
            nested.append(rel.as_posix())
    return sorted(nested)


def find_test_commands(root: Path) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    workflows = root / ".github" / "workflows"
    if workflows.is_dir():
        for wf in sorted(workflows.glob("*.y*ml")):
            wf_text = wf.read_text(encoding="utf-8", errors="ignore")
            for cmd in _workflow_run_commands(wf_text):
                # `${{ matrix.x }}` and `$NOX_SESSION` are CI-only; `--list-sessions` runs no tests.
                # A `{...}`/`[...]` line is a YAML/JSON literal, not a command.
                if (cmd and TEST_RUNNERS.search(cmd) and not cmd.startswith(("#", "-", "name:", "uses:", "{", "["))
                        and "${{" not in cmd and not _UNRESOLVED_SHELL_VAR.search(cmd)
                        and not _NON_RUN_FLAGS.search(cmd)
                        and not _INSTALL.match(cmd) and not _PLUMBING.match(cmd)):
                    found.append((cmd, f".github/workflows/{wf.name}"))
    makefile = root / "Makefile"
    if makefile.is_file() and re.search(r"^test\s*:", makefile.read_text(encoding="utf-8", errors="ignore"), re.MULTILINE):
        found.append(("make test", "Makefile"))
    for marker, cmd in (("go.mod", "go test ./..."), ("Cargo.toml", "cargo test"), ("pom.xml", "mvn -q test"),
                        ("build.gradle", "./gradlew test"), ("build.gradle.kts", "./gradlew test"),
                        ("noxfile.py", "nox"), ("tox.ini", "tox")):
        if (root / marker).is_file():
            found.append((cmd, marker))
    pkg = root / "package.json"
    if pkg.is_file():
        try:
            if json.loads(pkg.read_text(encoding="utf-8")).get("scripts", {}).get("test"):
                found.append(("npm test", "package.json"))
        except ValueError:
            pass
    pyproject = root / "pyproject.toml"
    # A tests/ folder means pytest only in a Python project (Rust and Go repos have one too).
    other_language = any((root / m).is_file() for m in ("Cargo.toml", "go.mod", "pom.xml", "build.gradle", "build.gradle.kts",
                                                        "package.json"))
    python_project = any((root / m).is_file() for m in ("pyproject.toml", "setup.py", "setup.cfg", "tox.ini"))
    python_tests = (root / "tests").is_dir() and (
        python_project or not other_language or any((root / "tests").rglob("*.py")))
    has_pytest = (root / "pytest.ini").is_file() or python_tests
    if pyproject.is_file():
        try:
            has_pytest |= "pytest" in tomllib.loads(pyproject.read_text(encoding="utf-8")).get("tool", {})
        except (tomllib.TOMLDecodeError, OSError):
            pass
    if has_pytest:
        found.append(("python -m pytest -q", "tests/ folder" if (root / "tests").is_dir() else "pytest config"))
    unique: dict[str, str] = {}
    for cmd, src in found:
        unique.setdefault(cmd, src)
    # Best first: the main test suite over type checks/linters/narrow subsets/benchmark workflows,
    # secondary JS commands in Python-primary repos (like Django with admin JS helpers), then runnable commands.
    js_primary = False
    if pkg.is_file():
        try:
            pkg_data = json.loads(pkg.read_text(encoding="utf-8"))
            js_primary = bool(
                any(pkg_data.get(k) for k in ("main", "module", "exports", "bin", "workspaces"))
                or find_ts_entries(root)
            )
        except (OSError, ValueError):
            pass
    non_js_repo = python_project and not js_primary
    return sorted(unique.items(), key=lambda item: (
        _side_check(item[0]) or bool(_SIDE_WORKFLOW.search(item[1])),
        non_js_repo and bool(_JS_TEST_CMD.match(item[0])),
        bool(_SUBSET_PYTEST.search(item[0])),
        not _runnable(item[0]),
    ))


# Shell plumbing that mentions a runner (`sed -i s/vitest/.../`, `xargs ... pytest`, `echo`) isn't the suite.
_PLUMBING = re.compile(r"(?:sed|xargs|echo|printf|cat|grep|find|ls|cd|export|set|cp|mv|rm|mkdir|touch|curl|wget|git|"
                       r"if|for|while|test)\b|\[")


# Installing a test tool (`pip install tox`, `npm ci`) mentions a runner but runs no tests.
_INSTALL = re.compile(
    r"(?:sudo\s+)?(?:(?:python3?|py)\s+-m\s+)?(?:pip3?|pipx|uv\s+(?:pip|tool)|poetry|pdm|conda|mamba|apt(?:-get)?|brew|choco|"
    r"npm|yarn|pnpm|bun|cargo|go|gem|dotnet|uv)\s+(?:install|add|ci|sync|get|update|upgrade)\b", re.IGNORECASE)


_SIDE_CHECKS = re.compile(
    r"--mypy|\bmypy\b|\bpyright\b|\bruff\b|\bflake8\b|\bpydocstyle\b|\bpylint\b|\bbandit\b|\bcodespell\b|\bdoc8\b|"
    r"\blint\b|\bcoveralls\b|--collect-only|benchmark|codspeed|"
    r"\b(?:tox|nox)\b.*\s-[es]\s*(?:typing|types?|mypy|docs?|lint\w*|style|format\w*|pre-?commit|check|pydocstyle|flake8|ruff)\b",
    re.IGNORECASE,
)


def _side_check(cmd: str) -> bool:
    """Type checks, linters and coverage uploads that only look like test runs."""
    return bool(_SIDE_CHECKS.search(cmd))


def _runnable(cmd: str) -> bool:
    words = cmd.split()
    while words and "=" in words[0] and not words[0].startswith("-"):  # FOO=1 pytest
        words = words[1:]
    return bool(words) and (words[0] in ("python", "python3") or shutil.which(words[0]) is not None)


def ground(root: Path) -> RepoFacts:
    root = root.resolve()
    packages = find_python_packages(root)
    return RepoFacts(
        root=root,
        python_packages=packages,
        ts_entries=find_ts_entries(root),
        source_language=source_api.detect_language(root),
        data_paths=find_data_paths(root, packages),
        db_tables=find_db_tables(root),
        db_files=find_db_files(root),
        test_commands=find_test_commands(root),
        migration_dirs=find_migration_dirs(root),
    )
