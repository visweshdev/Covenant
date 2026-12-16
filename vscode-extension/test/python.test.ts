import assert from "node:assert/strict";
import { test } from "node:test";
import {
  discoverPythonInterpreters,
  parsePyLauncherOutput,
  parseShebangPython,
  parseWhichOutput,
  type DiscoveryDeps,
} from "../src/python-discovery";

test("parsePyLauncherOutput handles modern and legacy py -0p lines and skips WindowsApps stubs", () => {
  const stdout = [
    "Installed Pythons found by py Launcher for Windows",
    " -V:3.14t *       C:\\Code\\Python\\python3.14t.exe",
    " -V:3.14          C:\\Code\\Python\\python.exe",
    " -3.12-64         C:\\Program Files\\Python312\\python.exe",
    " -3.11-64         C:\\Users\\alice\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe",
  ].join("\r\n");
  assert.deepEqual(parsePyLauncherOutput(stdout), [
    "C:\\Code\\Python\\python3.14t.exe",
    "C:\\Code\\Python\\python.exe",
    "C:\\Program Files\\Python312\\python.exe",
  ]);
});

test("parseShebangPython extracts interpreter paths from POSIX scripts", () => {
  assert.equal(parseShebangPython("#!/home/alice/.local/pipx/venvs/covenant-agents/bin/python\nimport sys\n"), "/home/alice/.local/pipx/venvs/covenant-agents/bin/python");
  assert.equal(parseShebangPython("#!/usr/bin/env python3\n"), "python3");
  assert.equal(parseShebangPython("#!/usr/bin/env -S python3\n"), "python3");
  assert.equal(parseShebangPython('#!"/opt/My Env/bin/python"\n'), "/opt/My Env/bin/python");
  assert.equal(parseShebangPython("#!/bin/sh\necho hi\n"), undefined);
});

test("parseWhichOutput filters WindowsApps stubs on Windows and non-paths on POSIX", () => {
  const winOut = [
    "C:\\Code\\Python\\python.exe",
    "C:\\Users\\alice\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe",
  ].join("\r\n");
  assert.deepEqual(parseWhichOutput(winOut, "win32"), ["C:\\Code\\Python\\python.exe"]);
  assert.deepEqual(parseWhichOutput("/usr/local/bin/python3\nnot a path\n/usr/bin/python3\n", "linux"), [
    "/usr/local/bin/python3",
    "/usr/bin/python3",
  ]);
});

test("discoverPythonInterpreters detects workspace, pipx, py -0p, covenant CLI, and global Pythons on Windows and ranks Covenant-ready first", async () => {
  const existing = new Set([
    "C:\\Users\\alice\\.local\\pipx\\venvs\\covenant-agents\\Scripts\\python.exe",
    "C:\\Code\\Python\\python.exe",
    "C:\\Code\\Python\\python3.14t.exe",
    "C:\\Program Files\\Python312\\python.exe",
    "C:\\Broken\\python.exe",
  ].map((p) => p.toLowerCase()));

  const probes: Record<string, { code: number; stdout: string }> = {
    python: { code: 0, stdout: "3.14\t0\tC:\\Code\\Python\\python.exe\n" },
    "c:\\code\\python\\python.exe": { code: 0, stdout: "3.14\t0\tC:\\Code\\Python\\python.exe\n" },
    "c:\\code\\python\\python3.14t.exe": { code: 0, stdout: "3.14\t0\tC:\\Code\\Python\\python3.14t.exe\n" },
    "c:\\users\\alice\\.local\\pipx\\venvs\\covenant-agents\\scripts\\python.exe": {
      code: 0,
      stdout: "3.13\t1\tC:\\Users\\alice\\.local\\pipx\\venvs\\covenant-agents\\Scripts\\python.exe\n",
    },
    "c:\\program files\\python312\\python.exe": {
      code: 0,
      stdout: "3.12\t1\tC:\\Program Files\\Python312\\python.exe\n",
    },
    "c:\\broken\\python.exe": { code: 1, stdout: "" },
  };

  const deps: DiscoveryDeps = {
    platform: "win32",
    env: { LOCALAPPDATA: "C:\\Users\\alice\\AppData\\Local" },
    homeDir: "C:\\Users\\alice",
    exists: (p) => existing.has(p.toLowerCase()),
    readDir: (dir) => (dir.toLowerCase().endsWith("pipx\\venvs") ? ["covenant-agents", "black"] : []),
    readFile: () => undefined,
    exec: async (cmd, args) => {
      if (cmd === "py" && args[0] === "-0p") {
        return {
          code: 0,
          stdout: [
            " -V:3.14t *       C:\\Code\\Python\\python3.14t.exe",
            " -V:3.14          C:\\Code\\Python\\python.exe",
            " -3.12-64         C:\\Program Files\\Python312\\python.exe",
            " -3.11-64         C:\\Broken\\python.exe",
          ].join("\r\n"),
        };
      }
      if (cmd === "where.exe" && args[0] === "covenant") {
        return { code: 0, stdout: "C:\\Code\\Python\\Scripts\\covenant.exe\r\n" };
      }
      if (cmd === "where.exe" && args[0] === "python") {
        return {
          code: 0,
          stdout: "C:\\Code\\Python\\python.exe\r\nC:\\Users\\alice\\AppData\\Local\\Microsoft\\WindowsApps\\python.exe\r\n",
        };
      }
      if (cmd === "where.exe" && args[0] === "python3") {
        return { code: 1, stdout: "" };
      }
      return probes[cmd.toLowerCase()] ?? { code: 1, stdout: "" };
    },
  };

  const found = await discoverPythonInterpreters("C:\\Work\\exp3", "python", deps);

  // Covenant-ready interpreters come first: pipx before py-launcher.
  assert.deepEqual(
    found.map((item) => ({
      value: item.value,
      source: item.source,
      isCurrent: item.isCurrent,
      hasCovenant: item.hasCovenant,
      version: item.version,
    })),
    [
      {
        value: "C:\\Users\\alice\\.local\\pipx\\venvs\\covenant-agents\\Scripts\\python.exe",
        source: "pipx",
        isCurrent: false,
        hasCovenant: true,
        version: "3.13",
      },
      {
        value: "C:\\Program Files\\Python312\\python.exe",
        source: "py-launcher",
        isCurrent: false,
        hasCovenant: true,
        version: "3.12",
      },
      {
        // "python" merged with C:\Code\Python\python.exe (no duplicate entry)
        value: "python",
        source: "covenant-cli",
        isCurrent: true,
        hasCovenant: false,
        version: "3.14",
      },
      {
        value: "C:\\Code\\Python\\python3.14t.exe",
        source: "py-launcher",
        isCurrent: false,
        hasCovenant: false,
        version: "3.14",
      },
    ],
  );
});

test("discoverPythonInterpreters finds POSIX workspace venv, shebang covenant CLI, and retains missing current", async () => {
  const existing = new Set([
    "/repo/.venv/bin/python",
    "/opt/covenant-env/bin/python",
    "/usr/bin/python3",
  ]);
  const probes: Record<string, { code: number; stdout: string }> = {
    "/repo/.venv/bin/python": { code: 0, stdout: "3.12\t1\t/repo/.venv/bin/python\n" },
    "/opt/covenant-env/bin/python": { code: 0, stdout: "3.11\t1\t/opt/covenant-env/bin/python\n" },
    "/usr/bin/python3": { code: 0, stdout: "3.11\t0\t/usr/bin/python3\n" },
  };
  const deps: DiscoveryDeps = {
    platform: "linux",
    env: {},
    homeDir: "/home/alice",
    exists: (p) => existing.has(p),
    readDir: () => [],
    readFile: (p) => (p === "/usr/local/bin/covenant" ? "#!/opt/covenant-env/bin/python\n" : undefined),
    exec: async (cmd, args) => {
      if (cmd === "which" && args[1] === "covenant") return { code: 0, stdout: "/usr/local/bin/covenant\n" };
      if (cmd === "which" && args[1] === "python3") return { code: 0, stdout: "/usr/bin/python3\n" };
      if (cmd === "which" && args[1] === "python") return { code: 1, stdout: "" };
      return probes[cmd] ?? { code: 1, stdout: "" };
    },
  };

  const found = await discoverPythonInterpreters("/repo", "/missing/python", deps);
  assert.deepEqual(
    found.map((item) => ({ value: item.value, source: item.source, hasCovenant: item.hasCovenant, runnable: item.runnable, isCurrent: item.isCurrent })),
    [
      { value: "/repo/.venv/bin/python", source: "workspace", hasCovenant: true, runnable: true, isCurrent: false },
      { value: "/opt/covenant-env/bin/python", source: "covenant-cli", hasCovenant: true, runnable: true, isCurrent: false },
      { value: "/usr/bin/python3", source: "global", hasCovenant: false, runnable: true, isCurrent: false },
      { value: "/missing/python", source: "current", hasCovenant: false, runnable: false, isCurrent: true },
    ],
  );
});
