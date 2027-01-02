import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import { test } from "node:test";
import * as vm from "node:vm";
import { rulePacks, starters } from "../src/prompts";

class MockElement {
  tagName: string;
  className = "";
  id = "";
  type = "";
  value = "";
  placeholder = "";
  title = "";
  disabled = false;
  open = false;
  tabIndex = 0;
  dataset: Record<string, string> = {};
  attributes = new Map<string, string>();
  children: (MockElement | string)[] = [];
  parent: MockElement | null = null;
  listeners = new Map<string, ((event: unknown) => void)[]>();
  scrolledIntoView = false;

  constructor(tagName: string) {
    this.tagName = tagName.toLowerCase();
  }

  append(...nodes: (MockElement | string)[]): void {
    for (const node of nodes) {
      if (node instanceof MockElement) node.parent = this;
      this.children.push(node);
    }
  }

  replaceChildren(...nodes: (MockElement | string)[]): void {
    this.children = [];
    this.append(...nodes);
  }

  setAttribute(name: string, value: string): void {
    this.attributes.set(name, value);
    if (name === "id") this.id = value;
    if (name === "class") this.className = value;
  }

  getAttribute(name: string): string | null {
    return this.attributes.get(name) ?? null;
  }

  addEventListener(type: string, listener: (event: unknown) => void): void {
    const list = this.listeners.get(type) ?? [];
    list.push(listener);
    this.listeners.set(type, list);
  }

  set textContent(value: string) {
    this.children = value ? [value] : [];
  }

  get textContent(): string {
    return this.children.map((c) => (typeof c === "string" ? c : c.textContent)).join("");
  }

  matches(selector: string): boolean {
    if (selector.startsWith("#")) return this.id === selector.slice(1);
    let rest = selector;
    const tagMatch = /^([a-z]+)/i.exec(rest);
    if (tagMatch) {
      if (this.tagName !== tagMatch[1].toLowerCase()) return false;
      rest = rest.slice(tagMatch[0].length);
    }
    const classes = this.className.split(/\s+/).filter(Boolean);
    while (rest.length > 0) {
      const clsMatch = /^\.([a-z0-9_-]+)/i.exec(rest);
      if (clsMatch) {
        if (!classes.includes(clsMatch[1])) return false;
        rest = rest.slice(clsMatch[0].length);
        continue;
      }
      const attrMatch = /^\[([^\]=]+)(?:="([^"]*)")?\]/.exec(rest);
      if (attrMatch) {
        const [, attr, attrVal] = attrMatch;
        if (attr.startsWith("data-")) {
          const key = attr.slice(5).replace(/-([a-z])/g, (_, ch: string) => ch.toUpperCase());
          if (!(key in this.dataset)) return false;
          if (attrVal !== undefined && this.dataset[key] !== attrVal) return false;
        } else {
          const val = this.attributes.get(attr);
          if (val === undefined) return false;
          if (attrVal !== undefined && val !== attrVal) return false;
        }
        rest = rest.slice(attrMatch[0].length);
        continue;
      }
      return false;
    }
    return true;
  }

  closest(selector: string): MockElement | null {
    let cur: MockElement | null = this;
    while (cur) {
      if (cur.matches(selector)) return cur;
      cur = cur.parent;
    }
    return null;
  }

  querySelectorAll(selector: string): MockElement[] {
    const hits: MockElement[] = [];
    const walk = (node: MockElement) => {
      for (const child of node.children) {
        if (child instanceof MockElement) {
          if (child.matches(selector)) hits.push(child);
          walk(child);
        }
      }
    };
    walk(this);
    return hits;
  }

  querySelector(selector: string): MockElement | null {
    return this.querySelectorAll(selector)[0] ?? null;
  }

  focus(): void {}

  scrollIntoView(): void {
    this.scrolledIntoView = true;
  }
}

function mountSidebar() {
  const panel = new MockElement("main");
  panel.id = "panel";
  const posted: unknown[] = [];
  let savedState: unknown = undefined;
  const windowListeners = new Map<string, ((event: unknown) => void)[]>();

  const context = {
    acquireVsCodeApi: () => ({
      getState: () => savedState,
      setState: (s: unknown) => { savedState = s; },
      postMessage: (msg: unknown) => posted.push(msg),
    }),
    document: {
      activeElement: null,
      getElementById: (id: string) => (id === "panel" ? panel : panel.querySelector(`#${id}`)),
      createElement: (tag: string) => new MockElement(tag),
      createElementNS: (_ns: string, tag: string) => new MockElement(tag),
    },
    window: {
      addEventListener: (type: string, fn: (event: unknown) => void) => {
        const list = windowListeners.get(type) ?? [];
        list.push(fn);
        windowListeners.set(type, list);
      },
    },
    setTimeout: () => 1,
    clearTimeout: () => {},
  };

  const scriptPath = path.resolve(__dirname, "../../media/sidebar.js");
  const source = fs.readFileSync(scriptPath, "utf8");
  vm.runInNewContext(source, context, { filename: scriptPath });

  const sendState = (state: Record<string, unknown>, revision = 1, workspaceId = 1) => {
    for (const fn of windowListeners.get("message") ?? []) {
      fn({ data: { type: "state", revision, workspaceId, state } });
    }
  };

  const click = (node: MockElement) => {
    for (const fn of panel.listeners.get("click") ?? []) {
      fn({ target: node });
    }
  };

  return { panel, posted, sendState, click };
}

test("starter prompts include non-empty capability tags", () => {
  assert.ok(starters.length >= 4);
  for (const starter of starters) {
    assert.ok(starter.id.length > 0);
    assert.ok(starter.title.length > 0);
    assert.ok(starter.tags.length > 0, `${starter.id} should declare capability tags`);
  }
});

test("sidebar stays CSP-safe with no innerHTML or inline style attribute writes", () => {
  const scriptPath = path.resolve(__dirname, "../../media/sidebar.js");
  const source = fs.readFileSync(scriptPath, "utf8");
  assert.doesNotMatch(source, /\binnerHTML\b/);
  assert.doesNotMatch(source, /\.style\./);
});

test("sidebar renders missing Python command strip, actionable empty Rules, and live Guide checklist", () => {
  const { panel, posted, sendState, click } = mountSidebar();
  assert.equal((posted[0] as { action?: string })?.action, "ready");

  sendState({ folder: "portfolio-website", missingPython: true, starters, reports: [] });

  // Overview shows inline install command strip and copy feedback
  const code = panel.querySelector("code");
  assert.equal(code?.textContent, "python -m pip install covenant-agents");
  const copyBtn = panel.querySelector("button.cmd-copy");
  assert.ok(copyBtn);
  click(copyBtn);
  assert.equal(panel.querySelector("button.cmd-copy")?.textContent, "Copied");

  // Switching to Rules shows actionable empty state instead of a dead end
  const rulesTab = panel.querySelector("#tab-rules");
  assert.ok(rulesTab);
  click(rulesTab);
  assert.match(panel.textContent, /Connect Python first/);
  assert.ok(panel.querySelector('button[data-action="python"]'));

  // Switching to Guide shows 0 / 3 progress and starter tags
  const guideTab = panel.querySelector("#tab-guide");
  assert.ok(guideTab);
  click(guideTab);
  assert.match(panel.textContent, /0 \/ 3/);
  const tags = panel.querySelectorAll("span.tag-chip").map((el) => el.textContent);
  assert.ok(tags.includes("API surface"));
  assert.ok(tags.includes("Secrets"));
});

test("sidebar renders rich findings, tab badges, protected paths, and rule badges", () => {
  const { panel, sendState, click } = mountSidebar();
  sendState({
    folder: "covenant-demo",
    policy: true,
    starters,
    status: {
      has_session: true,
      repo_covenant_changed: false,
      testCommands: ["pytest"],
      eventCount: 4,
      startedAt: "2026-12-13T10:00:00Z",
      protected: [{ clause: "C2", paths: ["data/**"], exclude: [] }],
      harnesses: [
        { id: "cursor", label: "Cursor", installed: true, detected: true, config_path: ".cursor/hooks.json" },
        { id: "gemini", label: "Gemini CLI", installed: true, detected: true, config_path: ".gemini/settings.json" },
        { id: "claude", label: "Claude Code", installed: false, detected: false, config_path: ".claude/settings.json" },
      ],
      recent: [],
      rules: [
        { id: "C1", kind: "SemanticInvariant", text: "Do not change public APIs", status: "enforced", checker: "api_surface_diff", response: "block", scope: ["mylib/"], blocks: 1 },
        { id: "C2", kind: "EffectProhibition", text: "Do not delete data/", status: "enforced", checker: "effect_monitor", response: "rollback", scope: ["data/**"], blocks: 0 },
      ],
    },
    reports: [
      { index: 0, id: "C1", clause: "Do not change public APIs", detail: "mylib.parse changed: a -> b", hint: "Keep the old signature", text: "C1", reminder: false },
    ],
  });

  // Overview shows rich finding card with repair hint, installed harnesses, and tab count badges
  assert.match(panel.textContent, /mylib\.parse changed: a -> b/);
  assert.match(panel.textContent, /Fix: Keep the old signature/);
  assert.match(panel.textContent, /Installed agent hooks/);
  assert.match(panel.textContent, /Cursor/);
  assert.match(panel.textContent, /Gemini CLI/);
  assert.equal(panel.querySelector("#tab-overview")?.querySelector("span.tab-badge")?.textContent, "1");
  assert.equal(panel.querySelector("#tab-rules")?.querySelector("span.tab-badge")?.textContent, "2");

  // Rules tab shows Protected paths and rule kind / status pills
  click(panel.querySelector("#tab-rules")!);
  assert.match(panel.textContent, /Protected paths/);
  assert.match(panel.textContent, /data\/\*\*/);
  const pills = panel.querySelectorAll("span.pill").map((el) => el.textContent);
  assert.ok(pills.includes("Review"));
  assert.ok(pills.includes("Passing"));
  assert.ok(pills.includes("Invariant"));
  assert.ok(pills.includes("Prohibition"));

  // Guide tab shows 3 / 3 completed checklist
  click(panel.querySelector("#tab-guide")!);
  assert.match(panel.textContent, /3 \/ 3/);
});

test("sidebar CSS enforces responsive wrapping, sticky tabs, and no mid-word button breaks", () => {
  const cssPath = path.resolve(__dirname, "../../media/sidebar.css");
  const css = fs.readFileSync(cssPath, "utf8");
  const panelBlock = /#panel\s*\{[^}]*\}/.exec(css)?.[0] ?? "";
  assert.doesNotMatch(panelBlock, /overflow-wrap:\s*anywhere/);
  assert.match(css, /\.btn\s*\{[^}]*overflow-wrap:\s*normal/s);
  assert.match(css, /\.count-pill\s*\{[^}]*white-space:\s*nowrap/s);
  assert.match(css, /\.pill\s*\{[^}]*white-space:\s*nowrap/s);
  assert.match(css, /\.status-pill\s*\{[^}]*white-space:\s*nowrap/s);
  assert.match(css, /\.tabs\s*\{[^}]*position:\s*sticky/s);
  assert.match(css, /\.action-grid\s*>\s*:last-child:nth-child\(odd\)\s*\{[^}]*grid-column:\s*1\s*\/\s*-1/s);
  assert.match(css, /@media\s*\(max-width:\s*300px\)\s*\{[^}]*\.action-grid\s*\{[^}]*grid-template-columns:\s*1fr/s);
  assert.match(css, /\.disclosure-title\s*\{[^}]*align-items:\s*flex-start/s);
});

test("pending draft replaces empty hero and demotes active hero to avoid competing primary CTAs", () => {
  const { panel, sendState } = mountSidebar();

  // Empty repo + pending draft: only the draft review hero renders
  sendState({ folder: "demo", policy: false, draft: "ready", starters, rulePacks, reports: [] });
  assert.equal(panel.querySelectorAll("button.btn-primary").length, 1);
  assert.match(panel.querySelector("button.btn-primary")?.textContent ?? "", /Write Rules/);
  assert.doesNotMatch(panel.textContent, /Give your agent clear rules/);

  // Existing policy + pending draft: underlying hero is demoted so Write Rules is the only primary CTA
  sendState({
    folder: "demo",
    policy: true,
    draft: "ready",
    starters,
    rulePacks,
    status: {
      has_session: true,
      repo_covenant_changed: false,
      testCommands: [],
      eventCount: 0,
      protected: [],
      harnesses: [],
      budgetUsage: {},
      recent: [],
      rules: [],
    },
    reports: [],
  });
  const primaryButtons = panel.querySelectorAll("button.btn-primary");
  assert.equal(primaryButtons.length, 1);
  assert.match(primaryButtons[0].textContent, /Write Rules/);
  assert.ok(panel.querySelector("section.demoted"));
});

test("finding hints render inline Markdown backticks as code spans without raw backticks", () => {
  const { panel, sendState } = mountSidebar();
  sendState({
    folder: "demo",
    policy: true,
    starters,
    rulePacks,
    status: {
      has_session: true,
      repo_covenant_changed: false,
      testCommands: ["python -m pytest -q"],
      eventCount: 2,
      protected: [],
      harnesses: [],
      budgetUsage: {},
      recent: [],
      rules: [{ id: "C3", kind: "TemporalObligation", text: "Run tests before committing", status: "enforced", checker: "trace_monitor", response: "block", blocks: 0 }],
    },
    reports: [
      {
        index: 0,
        id: "C3",
        clause: "Run tests before committing",
        detail: "Edited `app.py` after last test run",
        hint: "Run `python -m pytest -q` after your last edit (`covenant start` re-approves rules)",
        text: "C3",
        reminder: true,
      },
    ],
  });

  const hint = panel.querySelector("span.finding-hint");
  assert.ok(hint);
  assert.doesNotMatch(hint.textContent, /`/);
  const codes = hint.querySelectorAll("code.inline-code").map((el) => el.textContent);
  assert.deepEqual(codes, ["python -m pytest -q", "covenant start"]);
});

test("empty Overview shows live environment summary and Starter Prompts scrolls to #starter-prompts", () => {
  const { panel, sendState, click } = mountSidebar();
  sendState({
    folder: "demo",
    policy: false,
    pythonPath: "/work/.venv/bin/python",
    pythonVersion: "0.1.3",
    compilerBackend: "openai",
    isGitRepo: true,
    gitHooksInstalled: false,
    harnesses: [{ id: "cursor", label: "Cursor", installed: false, detected: true, config_path: ".cursor/hooks.json" }],
    starters,
    rulePacks,
    reports: [],
  });

  // Replaces duplicate prose card with live environment summary
  assert.doesNotMatch(panel.textContent, /From instruction to checks/);
  assert.match(panel.textContent, /Workspace environment/);
  assert.match(panel.textContent, /v0\.1\.3/);
  assert.match(panel.textContent, /OpenAI-compatible/);
  assert.match(panel.textContent, /detected: Cursor/);

  // Clicking Starter Prompts switches to Guide and scrolls to #starter-prompts
  const starterBtn = panel.querySelector('button[data-scroll="starter-prompts"]');
  assert.ok(starterBtn);
  click(starterBtn);
  const section = panel.querySelector("#starter-prompts");
  assert.ok(section);
  assert.equal(section.scrolledIntoView, true);
});

test("Guide handles pythonChecking/error states, Change Python, updated agent copy, packs, suggest, and docs", () => {
  const { panel, posted, sendState, click } = mountSidebar();

  // While checking Python on startup, Step 1 must not appear completed
  sendState({ folder: "demo", policy: false, pythonChecking: true, starters, rulePacks, reports: [] });
  click(panel.querySelector("#tab-guide")!);
  assert.match(panel.textContent, /0 \/ 3/);

  // With a non-missingPython error and no status, Step 1 must not appear completed
  sendState({ folder: "demo", policy: false, error: "CLI timed out", starters, rulePacks, reports: [] });
  assert.match(panel.textContent, /0 \/ 3/);

  // Once Python is ready, Step 1 shows interpreter detail + Change Python; Guide copy includes all harnesses and Gemini CLI
  sendState({
    folder: "demo",
    policy: false,
    pythonPath: "C:\\work\\.venv\\Scripts\\python.exe",
    pythonVersion: "0.1.3",
    compilerBackend: "auto",
    isGitRepo: true,
    starters,
    rulePacks,
    reports: [],
  });
  assert.match(panel.textContent, /1 \/ 3/);
  assert.match(panel.textContent, /Change Python/);
  assert.match(panel.textContent, /Claude Code, Cursor, Gemini CLI, Codex CLI, Copilot/);
  assert.match(panel.textContent, /VS Code, Cursor, Codex, or Gemini CLI/);
  assert.match(panel.textContent, /Rule packs & Git history/);
  assert.match(panel.textContent, /Suggest from Git History/);
  assert.match(panel.textContent, /Docs & settings/);

  const packChip = panel.querySelector('button.pack-chip[data-value="hotfix"]');
  assert.ok(packChip);
  click(packChip);
  assert.equal((posted.at(-1) as { action?: string; value?: string })?.action, "draftPack");
  assert.equal((posted.at(-1) as { action?: string; value?: string })?.value, "hotfix");

  const docsBtn = panel.querySelector('button[data-action="openDocs"][data-value="rules"]');
  assert.ok(docsBtn);
  click(docsBtn);
  assert.equal((posted.at(-1) as { action?: string; value?: string })?.action, "openDocs");
  assert.equal((posted.at(-1) as { action?: string; value?: string })?.value, "rules");
});

test("Overview surfaces hooks, budget usage meters, and Rules displays excluded protected paths and concise search placeholder", () => {
  const { panel, sendState, click } = mountSidebar();
  sendState({
    folder: "demo",
    policy: true,
    compilerBackend: "gemini",
    gitHooksInstalled: true,
    starters,
    rulePacks,
    status: {
      has_session: true,
      repo_covenant_changed: false,
      testCommands: ["pytest"],
      eventCount: 14,
      protected: [{ clause: "C2", paths: ["data/**"], exclude: ["data/cache/**"] }],
      harnesses: [{ id: "cursor", label: "Cursor", installed: true, detected: true, config_path: ".cursor/hooks.json" }],
      budgetUsage: {
        C4: { minutes: [12.5, 20], actions: [45, 50], cost_usd: null, cost_unavailable: true },
      },
      recent: [],
      rules: [
        { id: "C2", kind: "EffectProhibition", text: "Don't delete user data", status: "enforced", checker: "effect_monitor", response: "rollback", blocks: 0 },
        { id: "C4", kind: "EffectProhibition", text: "Stop after 20 minutes", status: "enforced", checker: "budget", response: "block", blocks: 0 },
      ],
    },
    reports: [],
  });

  // Enforcement strip & budget card visible on Overview without expanding Task activity
  const strip = panel.querySelector("section.status-strip");
  assert.ok(strip);
  assert.match(strip.textContent, /Git/);
  assert.match(strip.textContent, /Cursor/);
  assert.match(strip.textContent, /Google Gemini/);

  const budget = panel.querySelector("section.budget-card");
  assert.ok(budget);
  assert.match(budget.textContent, /12\.5 \/ 20 min/);
  assert.match(budget.textContent, /45 \/ 50/);
  assert.match(budget.textContent, /Cost telemetry unavailable/);
  assert.equal(budget.querySelectorAll("progress.budget-meter").length, 2);

  // Rules tab shows concise placeholder and excluded paths
  click(panel.querySelector("#tab-rules")!);
  const search = panel.querySelector("#rule-search");
  assert.equal(search?.placeholder, "Search rules, checkers, paths");
  const excludedChip = panel.querySelector("li.code-chip.excluded");
  assert.equal(excludedChip?.textContent, "data/cache/**");
});

test("Uninstall Hooks button visibility follows installed Git and agent hooks and disables while busy", () => {
  const { panel, posted, sendState, click } = mountSidebar();
  const baseStatus = {
    has_session: true,
    repo_covenant_changed: false,
    testCommands: [],
    eventCount: 0,
    protected: [],
    budgetUsage: {},
    recent: [],
    rules: [],
  };

  // Hidden when no Git or agent hooks are installed (even if an agent is detected)
  sendState({
    folder: "demo",
    policy: true,
    gitHooksInstalled: false,
    starters,
    rulePacks,
    status: {
      ...baseStatus,
      harnesses: [{ id: "cursor", label: "Cursor", installed: false, detected: true, config_path: ".cursor/hooks.json" }],
    },
    reports: [],
  });
  assert.equal(panel.querySelector('button[data-action="uninstall"]'), null);
  assert.match(panel.querySelector("section.status-strip")?.textContent ?? "", /Not installed/);
  assert.doesNotMatch(panel.textContent, /Installed agent hooks/);

  // Shown when only Git hooks are installed and posts the uninstall action
  sendState({
    folder: "demo",
    policy: true,
    gitHooksInstalled: true,
    starters,
    rulePacks,
    status: { ...baseStatus, harnesses: [] },
    reports: [],
  });
  const gitOnlyBtn = panel.querySelector('button[data-action="uninstall"]');
  assert.ok(gitOnlyBtn);
  assert.equal(gitOnlyBtn.textContent, "Uninstall Hooks");
  click(gitOnlyBtn);
  assert.equal((posted.at(-1) as { action?: string })?.action, "uninstall");

  // Shown when only an agent hook is installed, and disabled while another action is busy
  sendState({
    folder: "demo",
    policy: true,
    gitHooksInstalled: false,
    busy: "Uninstall hooks",
    starters,
    rulePacks,
    status: {
      ...baseStatus,
      harnesses: [{ id: "claude", label: "Claude Code", installed: true, detected: true, config_path: ".claude/settings.local.json" }],
    },
    reports: [],
  });
  const agentOnlyBtn = panel.querySelector('button[data-action="uninstall"]');
  assert.ok(agentOnlyBtn);
  assert.equal(agentOnlyBtn.disabled, true);

  // Environment card (no covenant.yaml): hidden when nothing installed, shown when hooks installed
  sendState({
    folder: "demo",
    policy: false,
    gitHooksInstalled: false,
    harnesses: [{ id: "codex", label: "Codex CLI", installed: false, detected: true, config_path: ".codex/hooks.json" }],
    starters,
    rulePacks,
    reports: [],
  });
  assert.equal(panel.querySelector('button[data-action="uninstall"]'), null);

  sendState({
    folder: "demo",
    policy: false,
    gitHooksInstalled: true,
    harnesses: [],
    starters,
    rulePacks,
    reports: [],
  });
  assert.ok(panel.querySelector('button[data-action="uninstall"]'));
  assert.match(panel.querySelector('button[data-action="uninstall"]')?.className ?? "", /\bbtn-secondary\b/);
});
