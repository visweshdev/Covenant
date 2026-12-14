import assert from "node:assert/strict";
import * as fs from "node:fs";
import * as path from "node:path";
import { test } from "node:test";
import * as vm from "node:vm";
import { starters } from "../src/prompts";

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
    const tagMatch = /^([a-z]+)?(?:\.([a-z0-9_-]+))?(?:\[([^\]=]+)(?:="([^"]*)")?\])?$/i.exec(selector);
    if (!tagMatch) return false;
    const [, tag, cls, attr, attrVal] = tagMatch;
    if (tag && this.tagName !== tag.toLowerCase()) return false;
    if (cls && !this.className.split(/\s+/).includes(cls)) return false;
    if (attr) {
      if (attr.startsWith("data-")) {
        const key = attr.slice(5).replace(/-([a-z])/g, (_, ch: string) => ch.toUpperCase());
        if (!(key in this.dataset)) return false;
        if (attrVal !== undefined && this.dataset[key] !== attrVal) return false;
      } else {
        const val = this.attributes.get(attr);
        if (val === undefined) return false;
        if (attrVal !== undefined && val !== attrVal) return false;
      }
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
