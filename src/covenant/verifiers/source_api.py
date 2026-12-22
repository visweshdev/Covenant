"""source_api_diff: the public API of a Go, Rust or Java project must not change.

Reads source files directly (no compiler needed), so it works on any machine:

    go    exported (capitalized) funcs, methods, types, struct fields, interface methods,
          consts and vars; skips _test.go, vendor/ and internal/ packages
    rust  `pub` fns, structs and their pub fields, enums and variants, traits and their
          methods, impl methods, consts, statics and type aliases (`pub(crate)` is private)
    java  public and protected classes, interfaces, enums, records and their members;
          overloads are tracked separately, so adding one is additive

Signatures are compared with whitespace normalized and parameter names removed, since
renaming a parameter doesn't break callers in these languages. Nested inline modules and
macros are not followed: treat this as a careful approximation of the compiler's view.

Clause params:
    language:       go | rust | java (default: detected)
    roots:          folders to scan (default: per language)
    baseline:       git ref (the runtime pins it to a sha at start)
    allow_additive: new public items are fine (default true)
"""

from __future__ import annotations

import io
import re
import subprocess
import tarfile
import tomllib
from collections.abc import Callable
from pathlib import Path

from ..feedback import ViolationReport
from ..ir import Clause
from .api_surface import _has_changed_files, diff_surfaces

Files = dict[str, str]  # repo-relative path -> source
EXTS = {"go": ".go", "rust": ".rs", "java": ".java"}
DEFAULT_ROOTS = {"go": ["."], "rust": ["src"], "java": ["src/main/java", "src"]}


class SourceApiError(RuntimeError):
    pass


def detect_language(repo: Path) -> str | None:
    if (repo / "go.mod").is_file():
        return "go"
    if (repo / "Cargo.toml").is_file():
        return "rust"
    if any((repo / f).is_file() for f in ("pom.xml", "build.gradle", "build.gradle.kts")):
        return "java"
    return None


_SKIP_MODULE_DIRS = ("test", "tests", "bench", "benches", "jmh", "example", "examples", "demo", "demos",
                     "sample", "samples", "fuzz", "xtask", "buildsrc", "docs", "doc", "internal")


def _is_non_api_module(name: str) -> bool:
    low = name.lower()
    return low.startswith(".") or any(
        low == s or low.endswith((f"-{s}", f"_{s}")) or low.startswith((f"{s}-", f"{s}_"))
        for s in _SKIP_MODULE_DIRS
    )


def detect_roots(repo: Path, language: str) -> list[str]:
    """Source roots for a project, including Rust workspace members and multi-module Java repos."""
    if language == "rust":
        roots: list[str] = []
        if (repo / "src").is_dir():
            roots.append("src")
        cargo = repo / "Cargo.toml"
        if cargo.is_file():
            try:
                ws = tomllib.loads(cargo.read_text(encoding="utf-8", errors="ignore")).get("workspace", {})
            except (tomllib.TOMLDecodeError, OSError):
                ws = {}
            exclude = {e.rstrip("/") for e in ws.get("exclude", []) if isinstance(e, str)}
            for member in ws.get("members", []):
                if not isinstance(member, str):
                    continue
                for path in sorted(repo.glob(member)):
                    if not path.is_dir():
                        continue
                    rel = path.relative_to(repo).as_posix()
                    if rel in exclude or any(_is_non_api_module(part) for part in rel.split("/")):
                        continue
                    if (path / "src").is_dir():
                        src_rel = f"{rel}/src"
                        if src_rel not in roots:
                            roots.append(src_rel)
        return roots or list(DEFAULT_ROOTS["rust"])
    if language == "java":
        roots = []
        if (repo / "src" / "main" / "java").is_dir():
            roots.append("src/main/java")
        for child in sorted(repo.iterdir()):
            if child.is_dir() and not _is_non_api_module(child.name) and (child / "src" / "main" / "java").is_dir():
                roots.append(f"{child.name}/src/main/java")
        return roots or list(DEFAULT_ROOTS["java"])
    return list(DEFAULT_ROOTS[language])


def _wanted(rel: str, language: str, roots: list[str]) -> bool:
    if not rel.endswith(EXTS[language]):
        return False
    parts = rel.split("/")
    if language == "go" and (rel.endswith("_test.go") or "vendor" in parts or "internal" in parts or "testdata" in parts):
        return False
    if language == "rust" and ("tests" in parts or "benches" in parts or "examples" in parts):
        return False
    if language == "java" and "test" in parts:
        return False
    return any(r in (".", "") or rel == r or rel.startswith(r.rstrip("/") + "/") for r in roots)


def working_tree_files(repo: Path, language: str, roots: list[str]) -> Files:
    out: Files = {}
    for path in repo.rglob(f"*{EXTS[language]}"):
        rel = path.relative_to(repo).as_posix()
        if ".git/" in rel or rel.startswith(("target/", "node_modules/", "build/")):
            continue
        if _wanted(rel, language, roots):
            out[rel] = path.read_text(encoding="utf-8", errors="ignore")
    return out


def baseline_files(repo: Path, ref: str, language: str, roots: list[str]) -> Files:
    archive = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", ref], capture_output=True, check=False)
    if archive.returncode != 0:
        raise SourceApiError(f"cannot read baseline {ref!r}: {archive.stderr.decode(errors='replace').strip()}")
    out: Files = {}
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        for member in tar.getmembers():
            if member.isfile() and _wanted(member.name, language, roots):
                f = tar.extractfile(member)
                if f is not None:
                    out[member.name] = f.read().decode("utf-8", errors="ignore")
    return out


# ----- lexical helpers ------------------------------------------------------------------


def strip_comments(src: str, language: str) -> str:
    """Remove comments, keep string literals (their contents are blanked to keep braces honest)."""
    out, i, n = [], 0, len(src)
    while i < n:
        c, nxt = src[i], src[i + 1] if i + 1 < n else ""
        if c == "/" and nxt == "/":
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif c == "/" and nxt == "*":
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
        elif c == '"' or (c == "`" and language == "go"):
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" and c == '"' else 1
            out.append(c + c)
            i = j + 1
        elif c == "'" and language != "rust":
            j = i + 1
            while j < n and src[j] != "'":
                j += 2 if src[j] == "\\" else 1
            out.append("''")
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def norm(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"\s*([(),<>\[\]{}:;*&=])\s*", r"\1", text).replace(",", ", ")


def split_top(text: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    depth = 0
    cur: list[str] = []
    prev = ""
    for ch in text:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}" or (ch == ">" and prev not in ("-", "=")):
            depth = max(0, depth - 1)
        if ch == sep and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        prev = ch
    if "".join(cur).strip():
        parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def blocks(src: str) -> list[tuple[str, str | None]]:
    """Split source into top-level (header, body) pairs: header up to `{` or `;`, body inside braces."""
    items: list[tuple[str, str | None]] = []
    i, n = 0, len(src)
    start = 0
    paren = 0
    while i < n:
        c = src[i]
        if c in "([":
            paren += 1
        elif c in ")]":
            paren -= 1
        elif c == ";" and paren == 0:
            items.append((src[start:i].strip(), None))
            start = i + 1
        elif c == "{" and paren == 0:
            depth, j = 1, i + 1
            while j < n and depth:
                depth += {"{": 1, "}": -1}.get(src[j], 0)
                j += 1
            items.append((src[start:i].strip(), src[i + 1 : j - 1]))
            i = j
            start = j
            continue
        elif c == "\n" and paren == 0 and not src[start:i].strip():
            start = i + 1
        i += 1
    if src[start:].strip():
        items.append((src[start:].strip(), None))
    return items


def _paren_group(text: str, open_at: int) -> tuple[str, int]:
    depth, j = 0, open_at
    while j < len(text):
        depth += {"(": 1, ")": -1}.get(text[j], 0)
        if depth == 0:
            return text[open_at + 1 : j], j + 1
        j += 1
    return text[open_at + 1 :], len(text)


# ----- Go -------------------------------------------------------------------------------


def _go_param_types(params: str) -> list[str]:
    parts = split_top(params)
    named = any(len(p.split(None, 1)) == 2 and not p.startswith(("...", "*", "[", "func", "map", "chan")) for p in parts)
    if not named:
        return [norm(p) for p in parts]
    types: list[str] = []
    pending = 0
    for p in parts:
        bits = p.split(None, 1)
        if len(bits) == 1:
            pending += 1
        else:
            types += [norm(bits[1])] * (pending + 1)
            pending = 0
    return types


def _go_sig(rest: str) -> str:
    """'(a, b int) (int, error)' -> '(int, int) (int, error)'."""
    rest = rest.strip()
    if not rest.startswith("("):
        return norm(rest)
    params, end = _paren_group(rest, 0)
    results = rest[end:].strip()
    if results.startswith("("):
        inner, _ = _paren_group(results, 0)
        results = "(" + ", ".join(_go_param_types(inner)) + ")"
    return f"({', '.join(_go_param_types(params))}) {norm(results)}".strip()


EMPTY_STRUCT = "EmptyStruct·"


def go_surface(files: Files) -> dict[str, str]:
    return {k: v.replace(EMPTY_STRUCT, "struct{}") for k, v in _go_surface(files).items()}


def _go_surface(files: Files) -> dict[str, str]:
    out: dict[str, str] = {}
    def exported(name: str) -> bool:
        return bool(name) and name[0].isupper()
    for rel, raw in sorted(files.items()):
        src = strip_comments(raw, "go")
        # `interface{}` is `any`; and an empty `{}` inside a signature would read as the start of the body.
        src = re.sub(r"\binterface\s*\{\s*\}", "any", src)
        src = re.sub(r"\bstruct\s*\{\s*\}", EMPTY_STRUCT, src)
        pkg_dir = rel.rsplit("/", 1)[0] if "/" in rel else "."
        prefix = f"{pkg_dir}:"
        for line_block in re.split(r"\n(?=[^\s})])", src):  # a new top-level declaration starts at column 0
            text = line_block.strip()
            m = re.match(r"func\s+\((\w+\s+)?\*?(\w+)(?:\[[^\]]*\])?\)\s+(\w+)\s*(?:\[[^\]]*\])?(\(.*)$", text, re.DOTALL)
            if m:
                recv, name, rest = m.group(2), m.group(3), m.group(4).split("{", 1)[0]
                if exported(recv) and exported(name):
                    out[f"{prefix}{recv}.{name}"] = "method " + _go_sig(rest)
                continue
            m = re.match(r"func\s+(\w+)\s*(\[[^\]]*\])?(\(.*)$", text, re.DOTALL)
            if m:
                if exported(m.group(1)):
                    out[f"{prefix}{m.group(1)}"] = f"func{norm(m.group(2) or '')} " + _go_sig(m.group(3).split("{", 1)[0])
                continue
            m = re.match(r"type\s+(\w+)(\[[^\]]*\])?\s+(struct|interface)\s*\{(.*)\}\s*$", text, re.DOTALL)
            if m:
                name, kind, body = m.group(1), m.group(3), m.group(4)
                if not exported(name):
                    continue
                out[f"{prefix}{name}"] = f"type {kind}{norm(m.group(2) or '')}"
                for member in body.split("\n"):
                    member = member.strip().rstrip(";")
                    if not member:
                        continue
                    if kind == "interface":
                        mm = re.match(r"(\w+)\s*(\(.*)$", member)
                        if mm and exported(mm.group(1)):
                            out[f"{prefix}{name}.{mm.group(1)}"] = _go_sig(mm.group(2))
                        elif re.fullmatch(r"[\w.]+", member):
                            out[f"{prefix}{name}.<embeds {member}>"] = "embedded"
                    elif re.fullmatch(r"\*?[\w.]+", member):
                        out[f"{prefix}{name}.<embeds {member}>"] = "embedded"
                    else:
                        fm = re.match(r"^(\w+(?:\s*,\s*\w+)*)\s+(.+?)\s*(`.*`)?$", member)
                        if fm:
                            for f in (x.strip() for x in fm.group(1).split(",")):
                                if exported(f):
                                    out[f"{prefix}{name}.{f}"] = norm(fm.group(2))
                continue
            m = re.match(r"type\s+(\w+)(\[[^\]]*\])?\s*(=?)\s*(.+)$", text, re.DOTALL)
            if m and exported(m.group(1)) and not text.startswith("type ("):
                out[f"{prefix}{m.group(1)}"] = f"type{norm(m.group(2) or '')} {'= ' if m.group(3) else ''}{norm(m.group(4))}"
                continue
            m = re.match(r"(const|var|type)\s*\((.*)\)\s*$", text, re.DOTALL)
            if m:
                kind = m.group(1)
                for entry in m.group(2).split("\n"):
                    e = entry.strip()
                    em = re.match(r"(\w+)\b\s*(.*)$", e)
                    if em and exported(em.group(1)):
                        detail = em.group(2).split("=", 1)[0].strip() if kind != "type" else em.group(2)
                        out[f"{prefix}{em.group(1)}"] = f"{kind} {norm(detail)}".strip()
                continue
            m = re.match(r"(const|var)\s+(\w+)\b\s*(.*)$", text, re.DOTALL)
            if m and exported(m.group(2)):
                out[f"{prefix}{m.group(2)}"] = f"{m.group(1)} {norm(m.group(3).split('=', 1)[0])}".strip()
    return out


# ----- Rust -----------------------------------------------------------------------------


def _rust_params(params: str) -> str:
    types = []
    for p in split_top(params):
        if re.fullmatch(r"&?\s*(mut\s+)?(?:'\w+\s+)?(mut\s+)?self", p):
            types.append(norm(p))
        elif ":" in p:
            types.append(norm(p.split(":", 1)[1]))
        else:
            types.append(norm(p))
    return ", ".join(types)


_RUST_NON_ABI_ATTRS = {"inline", "track_caller", "must_use", "cold", "deprecated", "allow", "expect", "warn", "doc"}


def _strip_rust_non_abi_attrs(text: str) -> str:
    """Drop Rust attributes that never affect caller compatibility (#[inline], #[track_caller], #[must_use], etc.)."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        if text[i : i + 2] == "#[":
            depth, j = 1, i + 2
            while j < n and depth:
                depth += {"[": 1, "]": -1}.get(text[j], 0)
                j += 1
            inner = text[i + 2 : j - 1].strip()
            name = re.match(r"([A-Za-z_]\w*)", inner)
            if name and name.group(1) in _RUST_NON_ABI_ATTRS:
                i = j
                continue
            out.append(text[i:j])
            i = j
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def _rust_fn(header: str) -> tuple[str, str] | None:
    m = re.search(r"\bfn\s+(\w+)\s*(<.*?>)?\s*\(", header, re.DOTALL)
    if not m:
        return None
    params, end = _paren_group(header, m.end() - 1)
    rest = norm(header[end:])
    quals = norm(_strip_rust_non_abi_attrs(header[: m.start()]).replace("pub", "", 1))
    return m.group(1), f"{quals + ' ' if quals else ''}fn{norm(m.group(2) or '')}({_rust_params(params)}){(' ' + rest) if rest else ''}"


def _rust_module(rel: str) -> str:
    parts = rel.split("/")
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts[-1] in ("lib.rs", "main.rs", "mod.rs"):
        parts = parts[:-1]
    else:
        parts[-1] = parts[-1][:-3]
    return "::".join(["crate", *parts])


HIDDEN = re.compile(r"#\[doc\s*\(\s*hidden\s*\)\]")


def _rust_tuple_struct_rest(rest: str) -> str:
    """For Rust tuple structs `pub struct Foo<T>(...)`, keep only `pub` fields in the public signature.

    Private tuple fields (like `pub struct Route<E>(Arc<Inner>)`) are opaque implementation details;
    changing them without changing `pub` fields is not a public API break.
    """
    depth = 0
    open_idx = -1
    for i, ch in enumerate(rest):
        if ch == "<":
            depth += 1
        elif ch == ">" and depth > 0:
            depth -= 1
        elif ch == "(" and depth == 0:
            open_idx = i
            break
    if open_idx < 0:
        return norm(rest)
    prefix = rest[:open_idx]
    if re.search(r"\bwhere\b", prefix):
        return norm(rest)
    inner, end = _paren_group(rest, open_idx)
    suffix = rest[end:]
    fields = split_top(inner)
    visible: list[str] = []
    has_pub = False
    for raw_field in fields:
        cleaned = re.sub(r"^(?:#\[[^\]]*\]\s*)+", "", raw_field.strip())
        if re.match(r"pub\s+(?!\()", cleaned):
            has_pub = True
            visible.append(norm(cleaned))
        else:
            visible.append("_")
    body_sig = f"({', '.join(visible)})" if has_pub else "(opaque)"
    return norm(f"{prefix}{body_sig} {suffix}")


def rust_surface(files: Files) -> dict[str, str]:
    out: dict[str, str] = {}
    pub = re.compile(r"^(?:#\[[^\]]*\]\s*)*pub\s+(?!\()")
    for rel, raw in sorted(files.items()):
        module = _rust_module(rel)
        for header, body in blocks(strip_comments(raw, "rust")):
            h = re.sub(r"^(?:#\[[^\]]*\]\s*)+", "", header)
            if h.startswith("impl"):
                m = re.match(r"impl\s*(<.*?>)?\s*(?:([\w:<>, ]+?)\s+for\s+)?([\w:]+)", h, re.DOTALL)
                if not m or m.group(2) or body is None:
                    continue  # trait impls follow the trait; skip
                target = m.group(3).split("::")[-1]
                for mh, _ in blocks(body):
                    if pub.match(mh.strip()) and not HIDDEN.search(mh):
                        fn = _rust_fn(mh)
                        if fn:
                            out[f"{module}::{target}::{fn[0]}"] = fn[1]
                continue
            if not pub.match(h) or HIDDEN.search(header):
                continue  # `#[doc(hidden)]` items aren't public API by Rust convention
            fn = _rust_fn(h)
            if fn and re.match(r"^(?:#\[[^\]]*\]\s*)*pub\s+(?:const\s+|async\s+|unsafe\s+|extern\s+\S+\s+)*fn\b", h):
                out[f"{module}::{fn[0]}"] = fn[1]
                continue
            m = re.match(r"pub\s+(struct|enum|trait|union)\s+(\w+)\s*(.*)$", h, re.DOTALL)
            if m:
                kind, name, rest = m.groups()
                key = f"{module}::{name}"
                sig_rest = _rust_tuple_struct_rest(rest) if (kind == "struct" and body is None) else norm(rest)
                out[key] = f"{kind} {sig_rest}".strip()
                if body is None:
                    continue
                if kind in ("struct", "union"):
                    for field in split_top(body):
                        fm = re.match(r"pub\s+(?!\()(\w+)\s*:\s*(.+)$", field.strip(), re.DOTALL)
                        if fm:
                            out[f"{key}::{fm.group(1)}"] = norm(fm.group(2))
                elif kind == "enum":
                    for variant in split_top(body):
                        vm = re.match(r"(?:#\[[^\]]*\]\s*)*(\w+)\s*(.*)$", variant.strip(), re.DOTALL)
                        if vm:
                            out[f"{key}::{vm.group(1)}"] = norm(vm.group(2)) or "variant"
                elif kind == "trait":
                    for th, _ in blocks(body):
                        fn = _rust_fn(th)
                        if fn:
                            out[f"{key}::{fn[0]}"] = fn[1]
                continue
            m = re.match(r"pub\s+(const|static|type)\s+(?:mut\s+)?(\w+)\s*(.*)$", h, re.DOTALL)
            if m:
                detail = m.group(3).split("=", 1)[0] if m.group(1) != "type" else m.group(3)
                out[f"{module}::{m.group(2)}"] = f"{m.group(1)} {norm(detail)}".strip()
                continue
            m = re.match(r"pub\s+(?:use)\s+(.+)$", h, re.DOTALL)
            if m:
                out[f"{module}::<use {norm(m.group(1))}>"] = "re-export"
    return out


# ----- Java -----------------------------------------------------------------------------

_JAVA_TYPE = re.compile(r"\b(class|interface|enum|record|@interface)\s+(\w+)")
_JAVA_MODS = {"public", "protected", "private", "static", "final", "abstract", "default", "synchronized", "native", "strictfp", "transient", "volatile", "sealed", "non-sealed"}


def _java_params(params: str) -> str:
    types = []
    for p in split_top(params):
        p = re.sub(r"@\w+(\([^)]*\))?\s*", "", p).replace("final ", "").strip()
        bits = p.rsplit(None, 1)
        types.append(norm(bits[0] if len(bits) == 2 else p))
    return ", ".join(types)


def java_surface(files: Files) -> dict[str, str]:
    out: dict[str, str] = {}
    for _rel, raw in sorted(files.items()):
        src = strip_comments(raw, "java")
        pm = re.search(r"\bpackage\s+([\w.]+)\s*;", src)
        package = pm.group(1) if pm else ""
        for header, body in blocks(src):
            h = re.sub(r"@\w+(\([^)]*\))?\s*", "", header)
            tm = _JAVA_TYPE.search(h)
            if not tm or body is None:
                continue
            mods = set(h[: tm.start()].split())
            if "public" not in mods:
                continue
            kind, name = tm.groups()
            key = f"{package}.{name}" if package else name
            out[key] = f"{' '.join(sorted(mods - {'public'}))} {kind} {norm(h[tm.end():])}".strip()
            in_interface = kind in ("interface", "@interface")
            members = body
            if kind == "enum":  # constants come first, up to the first ';'
                constants, _, members = body.partition(";")
                for const in split_top(constants):
                    cm = re.match(r"(\w+)", const.strip())
                    if cm:
                        out[f"{key}.{cm.group(1)}"] = "enum constant"
            for mh, _ in blocks(members):
                m_h = re.sub(r"@\w+(\([^)]*\))?\s*", "", mh).strip()
                if not m_h or _JAVA_TYPE.search(m_h.split("(", 1)[0]) or m_h.startswith(("static {", "{")) or m_h == "static":
                    continue
                words = m_h.split("(", 1)[0].split()
                visible = "public" in words or "protected" in words or (in_interface and "private" not in words)
                if not visible:
                    continue
                is_method = "(" in m_h and ("=" not in m_h or m_h.index("(") < m_h.index("="))
                if is_method:
                    before, after = m_h.split("(", 1)
                    names = before.split()
                    member = names[-1]
                    params, end = _paren_group("(" + after, 0)
                    tail = norm(("(" + after)[end:])
                    ret = " ".join(w for w in names[:-1] if w not in _JAVA_MODS) or "<init>"
                    mods_kept = " ".join(w for w in names[:-1] if w in ("static", "abstract", "final", "default", "protected"))
                    plist = _java_params(params)
                    out[f"{key}.{member}({plist})"] = f"{mods_kept + ' ' if mods_kept else ''}{norm(ret)}{(' ' + tail) if tail else ''}"
                else:
                    decl = m_h.split("=", 1)[0].split()
                    if len(decl) >= 2:
                        field = decl[-1]
                        ftype = " ".join(w for w in decl[:-1] if w not in _JAVA_MODS)
                        mods_kept = " ".join(w for w in decl[:-1] if w in ("static", "final", "protected"))
                        out[f"{key}.{field}"] = f"{mods_kept + ' ' if mods_kept else ''}{norm(ftype)}"
    return out


# ----- where an item lives ---------------------------------------------------------------


def _names(symbol: str, language: str) -> tuple[str, list[str]]:
    """(scope, [item name, enclosing name, ...]) from a surface key."""
    if language == "go":
        scope, _, rest = symbol.partition(":")
        parts = rest.split(".")
    elif language == "rust":
        parts = symbol.split("::")
        scope = "::".join(parts[:-1])
    else:
        bare = symbol.split("(", 1)[0]
        parts = bare.split(".")
        scope = ".".join(parts[:-1])
    names = [re.sub(r"^<(?:embeds|use)\s+(.+)>$", r"\1", n).split(".")[-1].split("::")[-1] for n in reversed(parts)]
    return scope, [n for n in names if re.fullmatch(r"\w+", n)]


def _candidate_files(files: Files, symbol: str, language: str, scope: str) -> list[str]:
    if language == "go":
        return [f for f in files if (f.rsplit("/", 1)[0] if "/" in f else ".") == scope]
    if language == "rust":  # the deepest module whose path is a prefix of the item's path
        ranked = sorted(
            (f for f in files if symbol.startswith(_rust_module(f) + "::")),
            key=lambda f: -len(_rust_module(f)),
        )
        return ranked
    classes = [c for c in scope.split(".") if c[:1].isupper()]
    return [f for f in files if (classes and f.endswith(f"/{classes[0]}.java")) or f == f"{classes[0] if classes else ''}.java"] or list(files)


def _definition_patterns(name: str, language: str) -> list[re.Pattern[str]]:
    n = re.escape(name)
    if language == "go":
        strict = [rf"^\s*func\s+(?:\([^)]*\)\s*)?{n}\b", rf"^\s*type\s+{n}\b", rf"^\s*(?:const|var)\s+{n}\b"]
        loose = [rf"^\s*{n}(?:\s*,\s*\w+)*\s+[^=:(]", rf"^\s*{n}\s*\(", rf"^\s*{n}\b"]
    elif language == "rust":
        strict = [rf"\b(?:fn|struct|enum|trait|union|const|static|type|mod)\s+{n}\b"]
        loose = [rf"^\s*(?:pub\s+)?{n}\s*[:({{,]", rf"^\s*(?:pub\s+)?{n}\b"]
    else:
        strict = [rf"\b(?:class|interface|enum|record|@interface)\s+{n}\b", rf"\b(?:public|protected)\b[^=;(]*\b{n}\s*\("]
        loose = [rf"\b{n}\s*\(", rf"\b{n}\s*[;=,]", rf"^\s*{n}\b"]
    return [re.compile(x) for x in strict + loose]


def locate(symbol: str, language: str, files: Files, enclosing_only: bool = False) -> tuple[str, int] | None:
    """(file, 1-based line) of an item's definition; with enclosing_only, of the type around it."""
    scope, names = _names(symbol, language)
    candidates = _candidate_files(files, symbol, language, scope)
    for name in names[1:] if enclosing_only else names:
        for pattern in _definition_patterns(name, language):
            for rel in candidates:
                for i, line in enumerate(files[rel].splitlines(), 1):
                    if pattern.search(line):
                        return rel, i
    return None


SURFACES: dict[str, Callable[[Files], dict[str, str]]] = {"go": go_surface, "rust": rust_surface, "java": java_surface}


def _go_type_params_compatible(old_tp: str, new_tp: str) -> bool:
    """True when Go generic constraints stayed the same or widened to `any` (e.g. `T comparable` -> `T any`)."""
    if old_tp == new_tp:
        return True
    if not (old_tp.startswith("[") and old_tp.endswith("]") and new_tp.startswith("[") and new_tp.endswith("]")):
        return False
    old_parts = split_top(old_tp[1:-1])
    new_parts = split_top(new_tp[1:-1])
    if len(old_parts) != len(new_parts):
        return False
    for o, n in zip(old_parts, new_parts):
        if o == n:
            continue
        ob, nb = o.split(None, 1), n.split(None, 1)
        if len(ob) == 2 and len(nb) == 2 and ob[0] == nb[0] and nb[1].strip() == "any":
            continue
        return False
    return True


def _rust_generics_compatible(old_gen: str, new_gen: str) -> bool:
    """True when inline Rust generic bounds stayed the same or relaxed (`<T:Ord + Send>` -> `<T>`)."""
    if old_gen == new_gen:
        return True
    if not (old_gen.startswith("<") and old_gen.endswith(">") and new_gen.startswith("<") and new_gen.endswith(">")):
        return False
    old_params, new_params = split_top(old_gen[1:-1]), split_top(new_gen[1:-1])
    if len(old_params) != len(new_params):
        return False
    for o, n in zip(old_params, new_params):
        if o == n:
            continue
        if o.startswith("const ") or n.startswith("const "):
            return False  # const generics (e.g. `const N: usize`) must match
        o_name, _, o_bs = o.partition(":")
        n_name, _, n_bs = n.partition(":")
        if o_name.strip() != n_name.strip():
            return False
        old_set = {x.strip() for x in o_bs.split("+") if x.strip()}
        new_set = {x.strip() for x in n_bs.split("+") if x.strip()}
        if not new_set <= old_set:
            return False
    return True


def _rust_where_compatible(old_where: str, new_where: str) -> bool:
    if old_where == new_where:
        return True
    if not new_where.strip():
        return True

    def bounds(where: str) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for clause in split_top(where):
            ty, _, bs = clause.partition(":")
            out[ty.strip()] = {x.strip() for x in bs.split("+") if x.strip()}
        return out

    old, new = bounds(old_where), bounds(new_where)
    return all(ty in old and bs <= old[ty] for ty, bs in new.items())


def compatible(before: str, after: str, language: str) -> bool:
    """A changed item every existing caller still compiles against.

    Go: a function gains a trailing variadic parameter (`f(a)` still calls `f(a, opts...)`),
        or a generic type constraint relaxes to `any` (`[T comparable]` -> `[T any]`).
    Rust: a function or type drops trait bounds from inline generics or its where clause."""
    if language == "go":
        b = re.match(r"^(func|method)(\[.*\])? \((.*?)\)(.*)$", before)
        a = re.match(r"^(func|method)(\[.*\])? \((.*?)\)(.*)$", after)
        if b and a and b.group(1) == a.group(1) and b.group(4) == a.group(4):
            tp_ok = _go_type_params_compatible(b.group(2) or "", a.group(2) or "")
            if not tp_ok:
                return False
            old, new = split_top(b.group(3)), split_top(a.group(3))
            if old == new:
                return True
            return len(new) == len(old) + 1 and new[:-1] == old and new[-1].startswith("...") and not any(
                p.startswith("...") for p in old)
        return False
    if language == "rust":
        b_parts = re.split(r"\bwhere\b", before, maxsplit=1)
        a_parts = re.split(r"\bwhere\b", after, maxsplit=1)
        b_head, b_where = b_parts[0].strip(), b_parts[1].strip() if len(b_parts) > 1 else ""
        a_head, a_where = a_parts[0].strip(), a_parts[1].strip() if len(a_parts) > 1 else ""
        if not _rust_where_compatible(b_where, a_where):
            return False
        if b_head == a_head:
            return True
        bm = re.match(r"^([^<]+)(<.*?>)(.*)$", b_head)
        am = re.match(r"^([^<]+)(<.*?>)(.*)$", a_head)
        if bm and am and bm.group(1) == am.group(1) and bm.group(3) == am.group(3):
            return _rust_generics_compatible(bm.group(2), am.group(2))
        return False
    return False


def verify(clause: Clause, repo_root: Path, baseline: str | None = None) -> list[ViolationReport]:
    params = clause.params
    language = params.get("language") or detect_language(repo_root)
    if language not in SURFACES:
        raise SourceApiError(f"unsupported or undetected language {language!r} (go, rust, java)")
    roots = list(params.get("roots") or detect_roots(repo_root, language))
    ref = baseline or params.get("baseline", "HEAD")
    if not _has_changed_files(repo_root, ref, (EXTS[language],)):
        return []
    surface = SURFACES[language]
    old_files = baseline_files(repo_root, ref, language, roots)
    new_files = working_tree_files(repo_root, language, roots)
    before, after = surface(old_files), surface(new_files)
    diff = diff_surfaces(before, after)

    def report(symbol: str, old: str | None, new: str | None) -> ViolationReport:
        evidence = {"symbol": symbol, "before": old, "after": new, "language": language, "baseline": ref}
        # Point at the item in the working tree. A removed item points at the type around it (or
        # at the new overload, when only its parameters changed),
        # or, when there is none, at the top of the file it used to be in.
        scope, names = _names(symbol, language)
        still_named = new is None and any(_names(k, language)[0] == scope and _names(k, language)[1][:1] == names[:1] for k in after)
        place = locate(symbol, language, new_files, enclosing_only=new is None and not still_named)
        if place is None and new is None:
            was = locate(symbol, language, old_files)
            place = (was[0], 1) if was and was[0] in new_files else None
        if place:
            evidence["file"], evidence["line"] = place
        return ViolationReport.for_clause(clause, evidence)

    additive_ok = params.get("allow_additive", True)
    reports = [report(s, b, a) for s, (b, a) in diff.changed.items() if not (additive_ok and compatible(b, a, language))]
    reports += [report(s, b, None) for s, b in diff.removed.items()]
    if not additive_ok:
        reports += [report(s, None, a) for s, a in diff.added.items()]
    return reports
