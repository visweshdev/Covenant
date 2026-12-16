import { execFile } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

export type PythonSource =
  | "workspace"
  | "pipx"
  | "uv"
  | "covenant-cli"
  | "active-env"
  | "py-launcher"
  | "global"
  | "current";

export interface DiscoveredPython {
  /** Value to store in `covenant.pythonPath`. */
  value: string;
  /** Resolved executable path reported by Python, or the candidate path. */
  executable: string;
  source: PythonSource;
  isCurrent: boolean;
  runnable: boolean;
  hasCovenant: boolean;
  version?: string;
}

export interface ExecResult {
  code: number;
  stdout: string;
}

export interface DiscoveryDeps {
  platform: NodeJS.Platform;
  env: NodeJS.ProcessEnv;
  homeDir: string;
  exists(filePath: string): boolean;
  readDir(dirPath: string): string[];
  readFile(filePath: string): string | undefined;
  exec(command: string, args: string[], timeoutMs: number): Promise<ExecResult>;
}

interface RawCandidate {
  path: string;
  source: PythonSource;
  isCurrent?: boolean;
}

const SOURCE_PRIORITY: Record<PythonSource, number> = {
  workspace: 0,
  pipx: 1,
  uv: 2,
  "covenant-cli": 3,
  "active-env": 4,
  "py-launcher": 5,
  global: 6,
  current: 7,
};

const SOURCE_LABELS: Record<PythonSource, string> = {
  workspace: "Workspace environment",
  pipx: "pipx environment",
  uv: "uv tool environment",
  "covenant-cli": "Covenant CLI environment",
  "active-env": "Active environment",
  "py-launcher": "Python launcher",
  global: "Global Python",
  current: "Current interpreter",
};

const PROBE_SCRIPT = [
  "import importlib.util, sys",
  "v = f'{sys.version_info.major}.{sys.version_info.minor}'",
  "ok = '1' if importlib.util.find_spec('covenant') is not None else '0'",
  "print(f'{v}\\t{ok}\\t{sys.executable}')",
].join("; ");

const WINDOWS_STORE_STUB = /[\\/]Microsoft[\\/]WindowsApps[\\/]/i;

export function sourceLabel(source: PythonSource): string {
  return SOURCE_LABELS[source];
}

function defaultDeps(): DiscoveryDeps {
  return {
    platform: process.platform,
    env: process.env,
    homeDir: os.homedir(),
    exists(filePath: string): boolean {
      try {
        return fs.statSync(filePath).isFile();
      } catch {
        return false;
      }
    },
    readDir(dirPath: string): string[] {
      try {
        return fs.readdirSync(dirPath, { withFileTypes: true })
          .filter((entry) => entry.isDirectory())
          .map((entry) => entry.name);
      } catch {
        return [];
      }
    },
    readFile(filePath: string): string | undefined {
      try {
        return fs.readFileSync(filePath, "utf8").slice(0, 512);
      } catch {
        return undefined;
      }
    },
    exec(command: string, args: string[], timeoutMs: number): Promise<ExecResult> {
      return new Promise((resolve) => {
        execFile(
          command,
          args,
          { timeout: timeoutMs, maxBuffer: 1024 * 1024, windowsHide: true },
          (error, stdout) => {
            const code = error ? (typeof error.code === "number" ? error.code : -1) : 0;
            resolve({ code, stdout: String(stdout ?? "") });
          },
        );
      });
    },
  };
}

function pathLib(platform: NodeJS.Platform): typeof path.win32 | typeof path.posix {
  return platform === "win32" ? path.win32 : path.posix;
}

export function normalizeKey(filePath: string, platform: NodeJS.Platform): string {
  const trimmed = filePath.trim();
  const lib = pathLib(platform);
  const looksLikePath = trimmed.includes("/") || trimmed.includes("\\") || /^[A-Za-z]:/.test(trimmed);
  const normalized = looksLikePath ? lib.normalize(trimmed) : trimmed;
  return platform === "win32" ? normalized.toLowerCase() : normalized;
}

/** Parses `py -0p` stdout lines into Windows Python executable paths. */
export function parsePyLauncherOutput(stdout: string): string[] {
  const results: string[] = [];
  for (const rawLine of stdout.split(/\r?\n/)) {
    const match = rawLine.match(/^\s*-\S+(?:\s+\*)?\s+(.+?)\s*$/);
    if (!match) continue;
    const candidate = match[1].trim().replace(/^"(.*)"$/, "$1");
    if (!/^[A-Za-z]:[\\/]/.test(candidate)) continue;
    if (WINDOWS_STORE_STUB.test(candidate)) continue;
    results.push(candidate);
  }
  return results;
}

/** Parses a POSIX `#!` shebang line from a `covenant` CLI wrapper script. */
export function parseShebangPython(content: string): string | undefined {
  const firstLine = content.split(/\r?\n/, 1)[0]?.trim();
  if (!firstLine || !firstLine.startsWith("#!")) return undefined;
  const body = firstLine.slice(2).trim();
  if (!body) return undefined;
  if (body.startsWith('"')) {
    const end = body.indexOf('"', 1);
    return end > 1 ? body.slice(1, end) : undefined;
  }
  const parts = body.split(/\s+/);
  if (parts[0].endsWith("/env") && parts[1]) {
    const target = parts[1] === "-S" ? parts[2] : parts[1];
    return target && /python/i.test(target) ? target : undefined;
  }
  return /python/i.test(path.posix.basename(parts[0])) ? parts[0] : undefined;
}

/** Parses output of `where.exe` or `which -a` into candidate paths. */
export function parseWhichOutput(stdout: string, platform: NodeJS.Platform): string[] {
  const results: string[] = [];
  for (const rawLine of stdout.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    if (platform === "win32") {
      if (!/^[A-Za-z]:[\\/]/.test(line)) continue;
      if (WINDOWS_STORE_STUB.test(line)) continue;
    } else if (!line.startsWith("/")) {
      continue;
    }
    results.push(line);
  }
  return results;
}

function venvExecutables(envDir: string, platform: NodeJS.Platform): string[] {
  const lib = pathLib(platform);
  if (platform === "win32") {
    return [lib.join(envDir, "Scripts", "python.exe"), lib.join(envDir, "python.exe")];
  }
  return [lib.join(envDir, "bin", "python"), lib.join(envDir, "bin", "python3")];
}

function firstExisting(paths: string[], deps: DiscoveryDeps): string | undefined {
  return paths.find((candidate) => deps.exists(candidate));
}

function pipxVenvRoots(deps: DiscoveryDeps): string[] {
  const lib = pathLib(deps.platform);
  const roots: string[] = [];
  if (deps.env.PIPX_LOCAL_VENVS) roots.push(deps.env.PIPX_LOCAL_VENVS);
  if (deps.env.PIPX_HOME) roots.push(lib.join(deps.env.PIPX_HOME, "venvs"));
  roots.push(lib.join(deps.homeDir, ".local", "pipx", "venvs"));
  if (deps.platform === "win32") {
    roots.push(lib.join(deps.homeDir, "pipx", "venvs"));
    if (deps.env.LOCALAPPDATA) roots.push(lib.join(deps.env.LOCALAPPDATA, "pipx", "pipx", "venvs"));
  } else {
    roots.push(lib.join(deps.homeDir, ".local", "share", "pipx", "venvs"));
    if (deps.platform === "darwin") {
      roots.push(lib.join(deps.homeDir, "Library", "Application Support", "pipx", "venvs"));
    }
  }
  return roots;
}

function uvToolRoots(deps: DiscoveryDeps): string[] {
  const lib = pathLib(deps.platform);
  const roots: string[] = [];
  if (deps.env.UV_TOOL_DIR) roots.push(deps.env.UV_TOOL_DIR);
  if (deps.env.XDG_DATA_HOME) roots.push(lib.join(deps.env.XDG_DATA_HOME, "uv", "tools"));
  roots.push(lib.join(deps.homeDir, ".local", "share", "uv", "tools"));
  if (deps.platform === "win32") {
    if (deps.env.APPDATA) roots.push(lib.join(deps.env.APPDATA, "uv", "tools"));
    if (deps.env.LOCALAPPDATA) roots.push(lib.join(deps.env.LOCALAPPDATA, "uv", "tools"));
  }
  return roots;
}

function collectToolVenvs(roots: string[], source: "pipx" | "uv", deps: DiscoveryDeps): RawCandidate[] {
  const lib = pathLib(deps.platform);
  const out: RawCandidate[] = [];
  for (const root of roots) {
    const names = new Set<string>(["covenant-agents", "covenant"]);
    for (const dir of deps.readDir(root)) {
      if (dir.toLowerCase().startsWith("covenant")) names.add(dir);
    }
    for (const name of names) {
      const exe = firstExisting(venvExecutables(lib.join(root, name), deps.platform), deps);
      if (exe) out.push({ path: exe, source });
    }
  }
  return out;
}

function pythonsFromCovenantCli(cliPath: string, deps: DiscoveryDeps): string[] {
  const lib = pathLib(deps.platform);
  const out: string[] = [];
  const dir = lib.dirname(cliPath);
  if (deps.platform === "win32") {
    const scriptsPython = lib.join(dir, "python.exe");
    if (deps.exists(scriptsPython)) out.push(scriptsPython);
    if (lib.basename(dir).toLowerCase() === "scripts") {
      const parentPython = lib.join(lib.dirname(dir), "python.exe");
      if (deps.exists(parentPython)) out.push(parentPython);
    }
  } else {
    const content = deps.readFile(cliPath);
    const shebang = content ? parseShebangPython(content) : undefined;
    if (shebang && (!shebang.startsWith("/") || deps.exists(shebang))) out.push(shebang);
    for (const sibling of [lib.join(dir, "python"), lib.join(dir, "python3")]) {
      if (deps.exists(sibling)) out.push(sibling);
    }
  }
  return out;
}

async function locateOnPath(command: string, deps: DiscoveryDeps): Promise<string[]> {
  const locator = deps.platform === "win32" ? "where.exe" : "which";
  const args = deps.platform === "win32" ? [command] : ["-a", command];
  const res = await deps.exec(locator, args, 2000);
  if (res.code !== 0 || !res.stdout.trim()) return [];
  return parseWhichOutput(res.stdout, deps.platform);
}

async function probeInterpreter(
  candidate: string,
  deps: DiscoveryDeps,
): Promise<{ runnable: boolean; hasCovenant: boolean; version?: string; executable: string }> {
  const res = await deps.exec(candidate, ["-c", PROBE_SCRIPT], 3000);
  if (res.code !== 0) {
    return { runnable: false, hasCovenant: false, executable: candidate };
  }
  const line = res.stdout.trim().split(/\r?\n/).pop() ?? "";
  const [version, ok, executable] = line.split("\t");
  if (!version || (ok !== "0" && ok !== "1")) {
    return { runnable: false, hasCovenant: false, executable: candidate };
  }
  return {
    runnable: true,
    hasCovenant: ok === "1",
    version,
    executable: executable?.trim() || candidate,
  };
}

/**
 * Discovers Python interpreters across workspace venvs, pipx, uv tools, active envs,
 * the `covenant` CLI on PATH, Windows `py -0p`, and global PATH, probes them in parallel
 * for `covenant`, deduplicates, and sorts Covenant-ready interpreters first.
 */
export async function discoverPythonInterpreters(
  workspacePath: string,
  current: string,
  overrides?: Partial<DiscoveryDeps>,
): Promise<DiscoveredPython[]> {
  const deps: DiscoveryDeps = { ...defaultDeps(), ...overrides };
  const lib = pathLib(deps.platform);
  const raw: RawCandidate[] = [];

  if (current.trim()) {
    raw.push({ path: current.trim(), source: "current", isCurrent: true });
  }

  for (const dir of [".venv", "venv", ".env", "env"]) {
    const exe = firstExisting(venvExecutables(lib.join(workspacePath, dir), deps.platform), deps);
    if (exe) raw.push({ path: exe, source: "workspace" });
  }

  raw.push(...collectToolVenvs(pipxVenvRoots(deps), "pipx", deps));
  raw.push(...collectToolVenvs(uvToolRoots(deps), "uv", deps));

  for (const envVar of [deps.env.VIRTUAL_ENV, deps.env.CONDA_PREFIX]) {
    if (!envVar) continue;
    const exe = firstExisting(venvExecutables(envVar, deps.platform), deps);
    if (exe) raw.push({ path: exe, source: "active-env" });
  }

  const [pyLauncherRes, covenantPaths, pythonPaths, python3Paths] = await Promise.all([
    deps.platform === "win32" ? deps.exec("py", ["-0p"], 2000) : Promise.resolve({ code: 1, stdout: "" }),
    locateOnPath("covenant", deps),
    locateOnPath("python", deps),
    locateOnPath("python3", deps),
  ]);

  for (const cliPath of covenantPaths) {
    for (const exe of pythonsFromCovenantCli(cliPath, deps)) {
      raw.push({ path: exe, source: "covenant-cli" });
    }
  }

  if (pyLauncherRes.code === 0 && pyLauncherRes.stdout.trim()) {
    for (const exe of parsePyLauncherOutput(pyLauncherRes.stdout)) {
      if (deps.exists(exe)) raw.push({ path: exe, source: "py-launcher" });
    }
  }

  for (const exe of [...python3Paths, ...pythonPaths]) {
    if (deps.exists(exe)) raw.push({ path: exe, source: "global" });
  }

  const byPath = new Map<string, RawCandidate>();
  for (const item of raw) {
    const key = normalizeKey(item.path, deps.platform);
    const existing = byPath.get(key);
    if (!existing) {
      byPath.set(key, { ...item });
      continue;
    }
    if (item.isCurrent) existing.isCurrent = true;
    if (SOURCE_PRIORITY[item.source] < SOURCE_PRIORITY[existing.source]) {
      existing.source = item.source;
    }
  }

  const probed = await Promise.all(
    Array.from(byPath.values()).map(async (item) => {
      const info = await probeInterpreter(item.path, deps);
      return { item, info };
    }),
  );

  const byExecutable = new Map<string, DiscoveredPython>();
  for (const { item, info } of probed) {
    if (!info.runnable && !item.isCurrent) continue;
    const key = normalizeKey(info.executable, deps.platform);
    const existing = byExecutable.get(key);
    const entry: DiscoveredPython = {
      value: item.isCurrent ? current.trim() : item.path,
      executable: info.executable,
      source: item.source,
      isCurrent: Boolean(item.isCurrent),
      runnable: info.runnable,
      hasCovenant: info.hasCovenant,
      version: info.version,
    };
    if (!existing) {
      byExecutable.set(key, entry);
      continue;
    }
    if (entry.isCurrent) {
      existing.isCurrent = true;
      existing.value = entry.value;
    }
    if (SOURCE_PRIORITY[entry.source] < SOURCE_PRIORITY[existing.source]) {
      existing.source = entry.source;
    }
    if (entry.hasCovenant && !existing.hasCovenant) {
      existing.hasCovenant = true;
    }
    if (!existing.version && entry.version) {
      existing.version = entry.version;
    }
  }

  return Array.from(byExecutable.values()).sort((a, b) => {
    if (a.hasCovenant !== b.hasCovenant) return a.hasCovenant ? -1 : 1;
    if (a.runnable !== b.runnable) return a.runnable ? -1 : 1;
    const diff = SOURCE_PRIORITY[a.source] - SOURCE_PRIORITY[b.source];
    if (diff !== 0) return diff;
    return a.executable.localeCompare(b.executable);
  });
}
