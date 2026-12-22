"""ts_api_surface_diff: a TypeScript package's exported API must not change.

Runs the TypeScript compiler (the project's own copy) over the entry files and
records every exported name with its resolved type, plus public class and
interface members. The baseline commit is extracted inside node_modules so it
resolves dependency types exactly like the working tree does.

Clause params:
    entries:        entry files, e.g. ["src/index.ts"] (default: detected)
    baseline:       git ref (the runtime pins it to a sha at start)
    allow_additive: new exports are fine (default true)
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..feedback import ViolationReport
from ..git_archive import extract_git_archive, win_long_path
from ..ir import Clause
from .api_surface import _has_changed_files, diff_surfaces

EXTRACTOR = Path(__file__).with_name("ts_extract.js")
DEFAULT_ENTRIES = ["src/index.ts", "src/index.tsx", "src/index.mts", "src/exports/index.ts", "source/index.ts",
                   "index.ts", "lib/index.ts", "src/main.ts", "index.d.ts", "types/index.d.ts", "typings/index.d.ts"]
BUILD_DIRS = ("dist", "distribution", "build", "lib", "out", "esm", "cjs", "types")
SOURCE_DIRS = ("src", "src/exports", "source", "lib", "types", "typings", "")
SOURCE_EXTS = (".ts", ".tsx", ".mts", ".cts", ".d.ts", ".d.mts")


class TsSurfaceError(RuntimeError):
    pass


def _published_paths(data: dict) -> list[str]:
    """Files package.json points users at: types first, then the JavaScript entry."""
    found: list[str] = []

    def walk(value, key=""):
        if isinstance(value, str):
            if value.startswith(".") or "/" in value or value.endswith((".js", ".ts", ".mjs", ".cjs", ".mts")):
                found.append(value)
        elif isinstance(value, dict):
            # the package root (".") before subpaths; "types" before "import"/"default"
            items = sorted(value.items(), key=lambda kv: (kv[0] not in (".", "types", "typings"), kv[0] != "import"))
            for k, v in items:
                if not k.startswith("./") or k == "./":
                    walk(v, k)
        elif isinstance(value, list):
            for v in value:
                walk(v, key)

    for key in ("types", "typings"):
        walk(data.get(key))
    walk(data.get("exports"))
    for key in ("module", "main"):
        walk(data.get(key))
    return found


def _out_to_root(repo_root: Path) -> list[tuple[str, str]]:
    """(outDir, rootDir) pairs from the repo's tsconfig files, so built paths map back to source."""
    pairs = []
    for cfg in sorted(repo_root.glob("tsconfig*.json")):
        try:
            text = cfg.read_text(encoding="utf-8")
            opts = json.loads("\n".join(line for line in text.splitlines() if not line.strip().startswith("//"))).get("compilerOptions", {})
        except (ValueError, OSError):
            continue
        out, root = opts.get("outDir"), opts.get("rootDir")
        if isinstance(out, str):
            pairs.append((out.strip("./").rstrip("/"), (root or "src").strip("./").rstrip("/") if root != "." else ""))
    return pairs


def _source_for(repo_root: Path, published: str, pairs: list[tuple[str, str]]) -> str | None:
    path = published.lstrip("./")
    stem = path
    for ext in (".d.mts", ".d.cts", ".d.ts", ".mjs", ".cjs", ".js", ".mts", ".cts", ".tsx", ".ts"):
        if stem.endswith(ext):
            stem = stem[: -len(ext)]
            break
    if (repo_root / path).is_file() and path.endswith(SOURCE_EXTS):  # source or hand-written types in the repo
        return path
    candidates = []
    first, _, rest = stem.partition("/")
    for out, root in pairs:
        if out and (stem == out or stem.startswith(out + "/")):
            candidates.append(f"{root}/{stem[len(out) + 1:]}".lstrip("/"))
    if first in BUILD_DIRS and rest:
        candidates += [f"{d}/{rest}".lstrip("/") for d in SOURCE_DIRS]
        if "/" in rest:  # dist/esm/index.js, dist/src/index.d.ts
            candidates += [f"{d}/{rest.split('/', 1)[1]}".lstrip("/") for d in SOURCE_DIRS]
    else:
        candidates += [f"{d}/{stem}" for d in ("types", "typings", "src", "source")]
    candidates.append(stem)
    for cand in candidates:
        for ext in SOURCE_EXTS:
            if (repo_root / f"{cand}{ext}").is_file():
                return f"{cand}{ext}"
    return None


def detect_entries(repo_root: Path) -> list[str]:
    pkg = repo_root / "package.json"
    if pkg.is_file():
        data = json.loads(pkg.read_text(encoding="utf-8"))
        source = data.get("source")
        if isinstance(source, str) and (repo_root / source).is_file():
            return [source]
        pairs = _out_to_root(repo_root)
        for published in _published_paths(data):
            found = _source_for(repo_root, published, pairs)
            if found:
                return [found]
    for entry in DEFAULT_ENTRIES:
        if (repo_root / entry).is_file():
            return [entry]
    found = _workspace_entry(repo_root)
    if found:
        return [found]
    raise TsSurfaceError("no TypeScript entry file found; set params.entries")


def _workspace_entry(repo_root: Path) -> str | None:
    """In a monorepo, the published package named like the repo (zod's packages/zod, query's query-core, trpc's @trpc/server)."""
    patterns: list[str] = []
    try:
        ws = json.loads((repo_root / "package.json").read_text(encoding="utf-8")).get("workspaces")
        patterns += ws if isinstance(ws, list) else (ws or {}).get("packages", [])
    except (OSError, ValueError, AttributeError):
        pass
    pnpm = repo_root / "pnpm-workspace.yaml"
    if pnpm.is_file():
        patterns += [m.strip().strip("'\"") for m in
                     re.findall(r"^\s*-\s*(.+)$", pnpm.read_text(encoding="utf-8"), re.MULTILINE)]
    packages: list[tuple[str, str, Path]] = []
    for pattern in patterns:
        if pattern.startswith("!"):
            continue
        for pkg_json in sorted(repo_root.glob(f"{pattern.rstrip('/')}/package.json")):
            try:
                data = json.loads(pkg_json.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not data.get("private") and isinstance(data.get("name"), str) and data["name"]:
                full = data["name"].lower()
                short = full.rsplit("/", 1)[-1]
                packages.append((short, full, pkg_json.parent))
    repo_name = repo_root.name.lower().rsplit("__", 1)[-1]
    exact = [d for short, _, d in packages if short == repo_name or repo_name.endswith(short)]
    core = [d for short, _, d in packages if short in (f"{repo_name}-core", "core")]
    scoped = [
        (short, d)
        for short, full, d in packages
        if full.startswith(f"@{repo_name}/")
    ]
    scoped.sort(key=lambda item: (item[0] not in ("core", "server", "client"), item[0]))
    candidates = exact + core + [d for _, d in scoped]
    if not candidates and len(packages) == 1:
        candidates = [packages[0][2]]
    for chosen in dict.fromkeys(candidates):
        try:
            inner = detect_entries(chosen)
        except TsSurfaceError:
            continue
        return f"{chosen.relative_to(repo_root).as_posix()}/{inner[0]}"
    return None


def extract_full(root: Path, entries: list[str], timeout: float = 300) -> tuple[dict[str, str], dict[str, dict]]:
    """(surface, signatures): display strings per exported name, plus structured call signatures."""
    node = shutil.which("node")
    if node is None:
        raise TsSurfaceError("node is not installed")
    result = subprocess.run(
        [node, str(EXTRACTOR), str(root), *entries],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0:
        raise TsSurfaceError(result.stderr.strip() or f"extractor exited {result.returncode}")
    data = json.loads(result.stdout)
    return data["surface"], data.get("sigs", {})


def extract(root: Path, entries: list[str], timeout: float = 300) -> dict[str, str]:
    return extract_full(root, entries, timeout)[0]


def _ts_split_top(text: str, sep: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    cur: list[str] = []
    prev = ""
    for ch in text:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}" or (ch == ">" and prev != "="):
            depth = max(0, depth - 1)
        if ch == sep and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        prev = ch
    tail = "".join(cur).strip()
    if tail:
        parts.append(tail)
    return parts


def _strip_outer_parens(text: str) -> str:
    s = text.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        matched = True
        for i, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i < len(s) - 1:
                    matched = False
                    break
        if matched and depth == 0:
            s = s[1:-1].strip()
        else:
            break
    return s


def _ts_param_widened(old: str, new: str) -> bool:
    """True when every argument accepted by `old` is still accepted by `new`."""
    o, n = " ".join(old.split()), " ".join(new.split())
    if o == n:
        return True
    old_union = {_strip_outer_parens(x) for x in _ts_split_top(o, "|")}
    new_union = {_strip_outer_parens(x) for x in _ts_split_top(n, "|")}
    if old_union <= new_union:
        return True
    # T[] -> readonly T[] / ReadonlyArray<T> / Iterable<T>, and readonly T[] -> Iterable<T>.
    m_arr = re.fullmatch(r"(?:readonly\s+)?(.+)\[\]", o)
    if m_arr:
        elem = m_arr.group(1).strip()
        if n in (f"readonly {elem}[]", f"ReadonlyArray<{elem}>", f"Iterable<{elem}>"):
            return True
    return False


def _ts_return_narrowed(old: str, new: str) -> bool:
    """True when every return value of `new` still satisfies `old` (e.g. `R` -> `R & Extra`)."""
    o, n = _strip_outer_parens(" ".join(old.split())), _strip_outer_parens(" ".join(new.split()))
    if o == n:
        return True
    new_inter = {_strip_outer_parens(x) for x in _ts_split_top(n, "&")}
    return o in new_inter


def _ts_object_type_compatible(before: str, after: str) -> bool:
    """Exported `type Foo = { ... }` gaining optional properties (or methods on a callable type)."""
    if not (before.startswith("type {") and before.endswith("}") and after.startswith("type {") and after.endswith("}")):
        return False
    old_members = _ts_split_top(before[len("type {"):-1].strip(), ";")
    new_members = _ts_split_top(after[len("type {"):-1].strip(), ";")
    if not old_members or not new_members:
        return False
    old_set, new_set = set(old_members), set(new_members)
    if not old_set <= new_set:
        return False
    added = [m for m in new_members if m not in old_set]
    if not added:
        return True
    callable_type = any(re.match(r"^(?:<[^>]+>)?\s*\(", m) for m in old_members)
    for m in added:
        # An optional property (`readonly foo?: ...` or `foo?: ...`) never breaks callers;
        # a new method/property on a callable object type (returned by a library) is additive too.
        is_optional = bool(re.match(r"^(?:readonly\s+)?[\w$]+\?:", m))
        if not is_optional and not callable_type:
            return False
    return True


def signatures_compatible(before: dict, after: dict) -> bool:
    """True when every call that type-checked against `before` still type-checks against `after`.

    Parameter names don't matter to TypeScript callers. Existing parameters keep their kind
    (required may become optional) and accept at least the same types (`T` -> `T | U`); new
    parameters must be optional or a rest parameter; type parameters are unchanged and return
    types may narrow via intersection (`R` -> `R & Extra`).
    """
    if before.get("typeParams") != after.get("typeParams") or not _ts_return_narrowed(before.get("ret", ""), after.get("ret", "")):
        return False
    old, new = before.get("params", []), after.get("params", [])
    if len(new) < len(old):
        return False
    for o, n in zip(old, new):
        if not _ts_param_widened(o["type"], n["type"]) or o["rest"] != n["rest"]:
            return False
        if o["optional"] and not n["optional"]:
            return False
    extra = new[len(old):]
    if old and old[-1]["rest"] and extra:
        return False
    return all(n["optional"] or n["rest"] for n in extra)


def materialize(repo_root: Path, ref: str) -> Path:
    """Check out `ref` (read-only use) where node resolution reaches the repo's node_modules."""
    sha = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--verify", f"{ref}^{{commit}}"],
        capture_output=True, text=True,
        check=False,
    )
    if sha.returncode != 0:
        raise TsSurfaceError(f"cannot resolve baseline {ref!r}")
    node_modules = repo_root / "node_modules"
    base = node_modules / ".covenant-baseline" if node_modules.is_dir() else Path(tempfile.gettempdir()) / "covenant-baseline"
    dest = base / sha.stdout.strip()
    if (dest / ".complete").exists():
        return dest
    shutil.rmtree(win_long_path(dest), ignore_errors=True)
    archive = subprocess.run(["git", "-C", str(repo_root), "archive", "--format=tar", sha.stdout.strip()], capture_output=True, check=False)
    if archive.returncode != 0:
        raise TsSurfaceError(archive.stderr.decode(errors="replace").strip())
    dest.mkdir(parents=True, exist_ok=True)
    extract_git_archive(archive.stdout, dest)
    (dest / ".complete").write_text("", encoding="utf-8")
    return dest


_TS_WATCHED = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", "package.json", "tsconfig.json")


def verify(clause: Clause, repo_root: Path, baseline: str | None = None) -> list[ViolationReport]:
    params = clause.params
    entries = list(params.get("entries") or detect_entries(repo_root))
    ref = baseline or params.get("baseline", "HEAD")
    if not _has_changed_files(repo_root, ref, _TS_WATCHED):
        return []
    after, after_sigs = extract_full(repo_root, entries)
    before, before_sigs = extract_full(materialize(repo_root, ref), entries)
    diff = diff_surfaces(before, after)
    additive_ok = params.get("allow_additive", True)

    def compatible(symbol: str, old: str, new: str) -> bool:
        if not additive_ok:
            return False
        if symbol in before_sigs and symbol in after_sigs and signatures_compatible(before_sigs[symbol], after_sigs[symbol]):
            return True
        return _ts_object_type_compatible(old, new)

    def report(symbol: str, old: str | None, new: str | None) -> ViolationReport:
        entry, _, _ = symbol.partition(":")
        evidence = {"symbol": symbol, "before": old, "after": new, "exported_from": entry, "baseline": ref}
        return ViolationReport.for_clause(clause, evidence)

    def private(symbol: str) -> bool:  # `_name` and `#name` members are internal by convention
        return symbol.rsplit(":", 1)[-1].rsplit(".", 1)[-1].startswith(("_", "#"))

    reports = [report(s, b, a) for s, (b, a) in diff.changed.items() if not compatible(s, b, a) and not private(s)]
    reports += [report(s, b, None) for s, b in diff.removed.items() if not private(s)]
    if not additive_ok:
        reports += [report(s, None, a) for s, a in diff.added.items()]
    return reports
