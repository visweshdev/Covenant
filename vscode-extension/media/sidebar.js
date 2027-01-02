(() => {
  const vscode = acquireVsCodeApi();
  const panel = document.getElementById("panel");
  const SVG_NS = "http://www.w3.org/2000/svg";
  const INSTALL_COMMAND = "python -m pip install covenant-agents";
  const BUSY_ACTIONS = new Set([
    "compile", "approve", "init", "uninstall", "python", "test", "amend",
    "draftStarter", "draftPack", "suggest", "saveDraft", "discardDraft",
  ]);
  const COPY_ACTIONS = new Set(["copyInstall", "copyStarter", "copyMcp", "copyHandoff"]);
  const RULE_KINDS = {
    EffectProhibition: "Prohibition",
    SemanticInvariant: "Invariant",
    TemporalObligation: "Obligation",
  };
  const COMPILER_LABELS = {
    auto: "Auto",
    offline: "Offline",
    anthropic: "Anthropic",
    openai: "OpenAI-compatible",
    gemini: "Google Gemini",
    "claude-code": "Claude Code CLI",
    "codex-cli": "Codex CLI",
    "gemini-cli": "Gemini CLI",
  };
  const TAB_ORDER = ["overview", "rules", "guide"];
  const TABS = { overview: "Overview", rules: "Rules", guide: "Guide" };

  let revision;
  let workspaceId;
  let state;
  const previousTab = vscode.getState()?.tab;
  let tab = Object.hasOwn(TABS, previousTab) ? previousTab : "overview";
  const expanded = new Set();
  let guideExpanded;
  let activityExpanded = false;
  let query = "";
  let ruleFilter = "all";
  let copiedKey = null;
  let copiedTimer = null;

  function element(tag, className, ...children) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    for (const child of children) {
      if (child !== undefined && child !== null && child !== false && child !== "") {
        node.append(child);
      }
    }
    return node;
  }

  function svgEl(tag, attrs) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    return node;
  }

  function icon(name, size = 15, extraClass = "") {
    if (name === "seal") {
      const svg = svgEl("svg", {
        viewBox: "0 0 24 24", width: size, height: size, fill: "none",
        stroke: "currentColor", "stroke-linecap": "round", "aria-hidden": "true", focusable: "false",
        class: `icon icon-seal ${extraClass}`.trim(),
      });
      const g = svgEl("g", { transform: "rotate(-6 12 12)" });
      g.append(
        svgEl("path", { d: "M 16.9 6.9 A 7.2 7.2 0 1 0 16.9 17.1", "stroke-width": 3.1 }),
        svgEl("path", { d: "M 19.2 9.4 C 19.5 11, 19.5 13, 19.2 14.6", "stroke-width": 2.3, class: "seal-bar" }),
      );
      svg.append(g);
      return svg;
    }

    const svg = svgEl("svg", {
      viewBox: "0 0 16 16", width: size, height: size, fill: "none",
      stroke: "currentColor", "stroke-width": 1.5, "stroke-linecap": "round", "stroke-linejoin": "round",
      "aria-hidden": "true", focusable: "false",
      class: `icon ${extraClass}`.trim(),
    });

    const shapes = {
      check: [["path", { d: "M3.2 8.4 6.5 11.6 12.8 4.8" }]],
      checkCircle: [
        ["circle", { cx: 8, cy: 8, r: 6.2 }],
        ["path", { d: "M5.3 8.2 7.2 10.1 10.9 6.2" }],
      ],
      warning: [
        ["path", { d: "M8 2.2 14.2 13.2H1.8Z" }],
        ["path", { d: "M8 6.2v3.3" }],
        ["circle", { cx: 8, cy: 11.4, r: 0.55, fill: "currentColor", stroke: "none" }],
      ],
      error: [
        ["circle", { cx: 8, cy: 8, r: 6.2 }],
        ["path", { d: "M5.8 5.8 10.2 10.2M10.2 5.8 5.8 10.2" }],
      ],
      info: [
        ["circle", { cx: 8, cy: 8, r: 6.2 }],
        ["path", { d: "M8 7.3v3.5" }],
        ["circle", { cx: 8, cy: 5.1, r: 0.6, fill: "currentColor", stroke: "none" }],
      ],
      lock: [
        ["rect", { x: 3.2, y: 7.2, width: 9.6, height: 6.6, rx: 1.5 }],
        ["path", { d: "M5.3 7.2V5.3a2.7 2.7 0 0 1 5.4 0v1.9" }],
      ],
      copy: [
        ["rect", { x: 5.4, y: 5.4, width: 8, height: 8, rx: 1.4 }],
        ["path", { d: "M3.6 10.6h-.8a1.2 1.2 0 0 1-1.2-1.2V3.8a1.2 1.2 0 0 1 1.2-1.2h5.6a1.2 1.2 0 0 1 1.2 1.2v.8" }],
      ],
      search: [
        ["circle", { cx: 7.1, cy: 7.1, r: 4.5 }],
        ["path", { d: "m10.5 10.5 3.2 3.2" }],
      ],
      chevron: [["path", { d: "M6 3.5 10.5 8 6 12.5" }]],
      fileCode: [
        ["path", { d: "M9.5 1.8H4.2a1.2 1.2 0 0 0-1.2 1.2v10a1.2 1.2 0 0 0 1.2 1.2h7.6a1.2 1.2 0 0 0 1.2-1.2V5.3Z" }],
        ["path", { d: "M9.5 1.8v3.5H13" }],
      ],
      sparkles: [
        ["path", { d: "M8 1.8 9.3 5.7 13.2 7 9.3 8.3 8 12.2 6.7 8.3 2.8 7 6.7 5.7Z" }],
        ["path", { d: "M12.6 11.2v2.4M11.4 12.4h2.4" }],
      ],
      layers: [
        ["path", { d: "M8 2.2 13.6 5.4 8 8.6 2.4 5.4Z" }],
        ["path", { d: "M2.4 8.3 8 11.5l5.6-3.2" }],
        ["path", { d: "M2.4 11 8 14.2l5.6-3.2" }],
      ],
      history: [
        ["path", { d: "M3 8a5 5 0 1 0 1.4-3.5L2.5 6.4" }],
        ["path", { d: "M2.5 3.4v3h3" }],
        ["path", { d: "M8 5.4V8l2 1.3" }],
      ],
      settings: [
        ["circle", { cx: 8, cy: 8, r: 2.3 }],
        ["path", { d: "M8 2.1v1.4M8 12.5v1.4M2.1 8h1.4M12.5 8h1.4M3.8 3.8l1 1M11.2 11.2l1 1M12.2 3.8l-1 1M4.8 11.2l-1 1" }],
      ],
      external: [
        ["path", { d: "M9.5 2.5h4v4" }],
        ["path", { d: "M13.5 2.5 7.5 8.5" }],
        ["path", { d: "M12.2 9.2v3.1a1.2 1.2 0 0 1-1.2 1.2H3.7a1.2 1.2 0 0 1-1.2-1.2V5a1.2 1.2 0 0 1 1.2-1.2h3.1" }],
      ],
      gauge: [
        ["path", { d: "M3 11.8a5.8 5.8 0 1 1 10 0" }],
        ["path", { d: "M8 9.2 10.8 6.4" }],
        ["circle", { cx: 8, cy: 9.6, r: 0.9, fill: "currentColor", stroke: "none" }],
      ],
      plus: [["path", { d: "M8 3.2v9.6M3.2 8h9.6" }]],
      refresh: [
        ["path", { d: "M13.2 8a5.2 5.2 0 1 1-1.3-3.4" }],
        ["path", { d: "M12.5 2.2v2.9H9.6" }],
      ],
      beaker: [
        ["path", { d: "M6 2.2h4M6.6 2.2v3.6L3.4 11.7a1.5 1.5 0 0 0 1.3 2.2h6.6a1.5 1.5 0 0 0 1.3-2.2L9.4 5.8V2.2" }],
        ["path", { d: "M5 9.8h6" }],
      ],
      activity: [["path", { d: "M1.8 8.3h2.6l1.7-4.5 2.4 8.2 1.9-3.7h3.8" }]],
      terminal: [
        ["rect", { x: 1.8, y: 2.6, width: 12.4, height: 10.8, rx: 1.8 }],
        ["path", { d: "M4.6 6.2 6.8 8 4.6 9.8M8.2 9.8h3" }],
      ],
      folder: [["path", { d: "M2 4.3a1.2 1.2 0 0 1 1.2-1.2h3l1.3 1.5h5.3a1.2 1.2 0 0 1 1.2 1.2v6.1a1.2 1.2 0 0 1-1.2 1.2H3.2A1.2 1.2 0 0 1 2 11.9Z" }]],
      switch: [
        ["path", { d: "M3 5.5h10M10.4 3 13 5.5 10.4 8" }],
        ["path", { d: "M13 10.5H3M5.6 8 3 10.5 5.6 13" }],
      ],
      clock: [
        ["circle", { cx: 8, cy: 8, r: 6.2 }],
        ["path", { d: "M8 4.6V8l2.4 1.5" }],
      ],
    };

    for (const [tag, attrs] of shapes[name] ?? shapes.info) {
      svg.append(svgEl(tag, attrs));
    }
    return svg;
  }

  /** Split inline Markdown backticks into plain text and CSP-safe <code> spans. */
  function renderInlineCode(text) {
    const raw = String(text ?? "");
    const parts = [];
    const pattern = /`([^`]+)`/g;
    let lastIndex = 0;
    let match;
    while ((match = pattern.exec(raw)) !== null) {
      if (match.index > lastIndex) parts.push(raw.slice(lastIndex, match.index));
      parts.push(element("code", "inline-code", match[1]));
      lastIndex = pattern.lastIndex;
    }
    if (lastIndex < raw.length) parts.push(raw.slice(lastIndex));
    return parts.length ? parts : [raw];
  }

  function formatCompiler(backend) {
    return COMPILER_LABELS[backend] || backend || "Auto";
  }

  function compactPath(rawPath) {
    if (!rawPath) return "python";
    const normalized = String(rawPath).replace(/\\/g, "/");
    const parts = normalized.split("/").filter(Boolean);
    if (parts.length <= 3) return normalized;
    return `…/${parts.slice(-3).join("/")}`;
  }

  function isPythonReady(s) {
    return Boolean(
      s.folder
      && !s.restricted
      && !s.pythonChecking
      && !s.missingPython
      && (!s.error || s.status),
    );
  }

  function hookSummary(s) {
    const harnesses = s.status?.harnesses ?? s.harnesses ?? [];
    const installedAgents = harnesses.filter((h) => h.installed).map((h) => h.label);
    const detectedAgents = harnesses.filter((h) => !h.installed && h.detected).map((h) => h.label);
    const installedAll = [
      ...(s.gitHooksInstalled ? ["Git"] : []),
      ...installedAgents,
    ];
    return { installedAll, installedAgents, detectedAgents };
  }

  function copyKey(action, value) {
    return `${action}:${value ?? ""}`;
  }

  function markCopied(action, value) {
    copiedKey = copyKey(action, value);
    if (copiedTimer) clearTimeout(copiedTimer);
    copiedTimer = setTimeout(() => {
      copiedKey = null;
      copiedTimer = null;
      if (state) render();
    }, 1600);
  }

  function button(label, action, opts = {}) {
    const { primary = false, compact = false, value, iconName, ariaLabel, scrollTo, title } = opts;
    const isCopy = COPY_ACTIONS.has(action);
    const copied = isCopy && copiedKey === copyKey(action, value);
    const classes = ["btn", primary ? "btn-primary" : "btn-secondary"];
    if (compact) classes.push("btn-compact");
    if (copied) classes.push("is-copied");
    const displayIcon = copied ? icon("check", 14) : iconName ? icon(iconName, 14) : null;
    const displayLabel = copied ? "Copied" : label;
    const node = element("button", classes.join(" "), displayIcon, element("span", "", displayLabel));
    node.type = "button";
    node.dataset.action = action;
    if (value !== undefined) node.dataset.value = String(value);
    if (scrollTo) node.dataset.scroll = scrollTo;
    if (ariaLabel) node.setAttribute("aria-label", ariaLabel);
    if (title) node.title = title;
    return node;
  }

  function actionLayout(primaryBtn, secondaryBtns = []) {
    const parts = [];
    if (primaryBtn) parts.push(primaryBtn);
    const secondaries = secondaryBtns.filter(Boolean);
    if (secondaries.length) {
      parts.push(element("div", `action-grid${secondaries.length === 1 ? " single" : ""}`, ...secondaries));
    }
    return parts.length ? element("div", "action-stack", ...parts) : "";
  }

  function commandStrip(command, action) {
    const copied = copiedKey === copyKey(action);
    const copyBtn = element(
      "button",
      `cmd-copy${copied ? " is-copied" : ""}`,
      icon(copied ? "check" : "copy", 13),
      element("span", "", copied ? "Copied" : "Copy"),
    );
    copyBtn.type = "button";
    copyBtn.dataset.action = action;
    copyBtn.setAttribute("aria-label", `Copy command: ${command}`);
    return element("div", "cmd-strip", element("code", "", command), copyBtn);
  }

  function toneIcon(tone) {
    if (tone === "good") return "checkCircle";
    if (tone === "bad") return "error";
    if (tone === "warning") return "warning";
    return "info";
  }

  function statusCard(tone, statusLabel, title, description, { extra, primary, secondary = [], demoted = false } = {}) {
    const pill = element("div", "status-pill", icon(toneIcon(tone), 13), element("span", "", statusLabel));
    const copy = element("div", "status-copy", element("h1", "", title), element("p", "muted", description));
    let lead = primary;
    let rest = secondary;
    if (demoted && primary) {
      primary.className = primary.className.replace(/\bbtn-primary\b/, "btn-secondary");
      lead = null;
      rest = [primary, ...secondary];
    }
    return element("section", `card status-card ${tone}${demoted ? " demoted" : ""}`, pill, copy, extra, actionLayout(lead, rest));
  }

  function overviewHero(state, { demoted = false } = {}) {
    if (state.restricted) {
      return statusCard("warning", "Restricted mode", "Trust this workspace",
        "Covenant needs workspace trust to run Python, tests, or Git hooks.", {
          primary: button("Manage Workspace Trust", "trust", { primary: true, iconName: "lock" }),
          demoted,
        });
    }
    if (!state.folder) {
      return statusCard("neutral", "No repository", "Open a repository",
        "Open a local Git repository folder to draft and enforce Covenant rules.", {
          primary: button("Open Folder", "openFolder", { primary: true, iconName: "folder" }),
          demoted,
        });
    }
    if (state.missingPython) {
      return statusCard("warning", "Python setup", "Connect Covenant to Python",
        "Select an environment with covenant-agents installed, or install it in your terminal:", {
          extra: commandStrip(INSTALL_COMMAND, "copyInstall"),
          primary: button("Select Python", "python", { primary: true, iconName: "terminal" }),
          secondary: [button("Check Again", "refresh", { iconName: "refresh" })],
          demoted,
        });
    }
    if (state.error) {
      const secondary = [];
      if (state.policy) secondary.push(button("Open YAML", "openPolicy", { iconName: "fileCode" }));
      secondary.push(button("Show Output", "output", { iconName: "terminal" }));
      return statusCard("warning", "Check unavailable", "Covenant needs attention", state.error, {
        primary: button("Check Again", "refresh", { primary: true, iconName: "refresh" }),
        secondary,
        demoted,
      });
    }
    if (!state.policy) {
      return statusCard("neutral", "Setup needed", "Give your agent clear rules",
        "Draft rules from plain English, review the generated YAML, then start a task.", {
          primary: button("Draft Rules", "compile", { primary: true, iconName: "plus" }),
          secondary: [button("Starter Prompts", "tab", { value: "guide", scrollTo: "starter-prompts", iconName: "sparkles" })],
          demoted,
        });
    }
    if (!state.status) {
      return element("section", "card", element("p", "muted", "Checking workspace…"));
    }
    if (!state.status.has_session) {
      return statusCard("neutral", "Ready to start", "Your rules are ready",
        "Start a task to pin these rules and record the current Git baseline.", {
          primary: button("Set Up Hooks", "init", { primary: true, iconName: "lock" }),
          secondary: [
            button("Start Task", "approve", { iconName: "check" }),
            button("Open YAML", "openPolicy", { iconName: "fileCode" }),
          ],
          demoted,
        });
    }
    if (state.status.repo_covenant_changed) {
      return statusCard("warning", "Review required", "Rules changed on disk",
        "The approved rules still apply. Review covenant.yaml before starting a new task.", {
          primary: button("Open YAML", "openPolicy", { primary: true, iconName: "fileCode" }),
          secondary: [
            button("Start New Task", "approve", { iconName: "check" }),
            button("Check Now", "refresh", { iconName: "refresh" }),
          ],
          demoted,
        });
    }
    const issues = state.reports.filter((report) => !report.reminder);
    const reminders = state.reports.filter((report) => report.reminder);
    const secondary = state.status.testCommands.length
      ? [button("Run Tests", "test", { iconName: "beaker" })]
      : [];
    const primary = button("Check Now", "refresh", { primary: true, iconName: "refresh" });

    if (issues.length) {
      return statusCard("bad", "Review current changes",
        `${issues.length} ${issues.length === 1 ? "issue" : "issues"} to review`,
        "Open a finding below to jump straight to the relevant file or rule.",
        { primary, secondary, demoted });
    }
    if (reminders.length) {
      return statusCard("warning", "Before your next commit", "Follow-up needed",
        "Complete the remaining requirements below before committing.",
        { primary, secondary, demoted });
    }
    return statusCard("good", "Task active", "All current checks pass",
      "Your working tree matches every approved rule.",
      { primary, secondary, demoted });
  }

  function environmentCard(state) {
    const ready = isPythonReady(state);
    const pythonValue = state.pythonChecking
      ? "Checking interpreter…"
      : state.pythonVersion
        ? `${compactPath(state.pythonPath)} · v${state.pythonVersion}`
        : compactPath(state.pythonPath);
    const gitValue = state.isGitRepo === false
      ? "Not a Git repository"
      : state.gitHooksInstalled
        ? "Repository ready · Git hooks installed"
        : "Repository ready";
    const { installedAll, detectedAgents } = hookSummary(state);
    const hooksValue = installedAll.length
      ? installedAll.join(", ")
      : detectedAgents.length
        ? `None installed (detected: ${detectedAgents.join(", ")})`
        : "No agent hooks installed";
    const compilerValue = formatCompiler(state.compilerBackend);

    const row = (label, value, tone = "") => element("div", "env-row",
      element("span", "env-label", label),
      element("span", `env-value${tone ? ` ${tone}` : ""}`, value),
    );

    const actions = [
      button("Change Python", "python", { compact: true, iconName: "terminal" }),
      button("Settings", "openSettings", { compact: true, iconName: "settings" }),
    ];
    if (installedAll.length) {
      actions.push(button("Uninstall Hooks", "uninstall", { compact: true }));
    }

    return element("section", "card env-card",
      element("div", "section-header",
        element("h2", "section-title", "Workspace environment"),
        element("span", `count-pill${ready ? " good" : ""}`, state.pythonChecking ? "Checking" : ready ? "Ready" : "Setup"),
      ),
      element("div", "env-list",
        row("Python", pythonValue, ready ? "good" : ""),
        row("Git", gitValue, state.isGitRepo === false ? "warn" : ""),
        row("Hooks", hooksValue),
        row("Compiler", compilerValue),
      ),
      actionLayout(null, actions),
    );
  }

  function enforcementStrip(state) {
    const { installedAll, detectedAgents } = hookSummary(state);
    const hookChips = installedAll.length
      ? installedAll.map((label) => element("span", "pill good", label))
      : [element("span", "pill warn", detectedAgents.length ? "Not installed" : "None installed")];

    let uninstallBtn = "";
    if (installedAll.length) {
      uninstallBtn = element("button", "inline-link", element("span", "", "Uninstall Hooks"));
      uninstallBtn.type = "button";
      uninstallBtn.dataset.action = "uninstall";
      uninstallBtn.setAttribute("aria-label", "Uninstall Covenant hooks");
    }

    const settingsBtn = element("button", "inline-link", icon("settings", 12), element("span", "", "Settings"));
    settingsBtn.type = "button";
    settingsBtn.dataset.action = "openSettings";
    settingsBtn.setAttribute("aria-label", "Open Covenant settings");

    return element("section", "status-strip",
      element("div", "strip-row",
        element("span", "strip-label", "Hooks"),
        element("span", "strip-right",
          element("div", "strip-chips", ...hookChips),
          uninstallBtn,
        ),
      ),
      element("div", "strip-row",
        element("span", "strip-label", "Compiler"),
        element("span", "strip-right",
          element("span", "pill", formatCompiler(state.compilerBackend)),
          settingsBtn,
        ),
      ),
    );
  }

  function budgetMeter(label, used, max, unitLabel) {
    const pct = max > 0 ? (used / max) * 100 : 0;
    const tone = pct >= 100 ? "bad" : pct >= 80 ? "warn" : "";
    const progress = element("progress", `budget-meter${tone ? ` ${tone}` : ""}`);
    progress.setAttribute("max", String(max > 0 ? max : 1));
    progress.setAttribute("value", String(Math.min(Math.max(used, 0), max > 0 ? max : 1)));
    progress.setAttribute("aria-label", `${label}: ${unitLabel}`);
    return element("div", "budget-metric",
      element("div", "budget-metric-head",
        element("span", "muted", label),
        element("span", `budget-value${tone ? ` ${tone}` : ""}`, unitLabel),
      ),
      progress,
    );
  }

  function budgetSection(budgetUsage, rules) {
    const entries = Object.entries(budgetUsage ?? {});
    if (!entries.length) return "";
    const ruleMap = new Map((rules ?? []).map((r) => [r.id, r]));
    const cards = entries.map(([clauseId, data]) => {
      const rule = ruleMap.get(clauseId);
      const metrics = [];
      if (Array.isArray(data.minutes) && data.minutes.length === 2) {
        metrics.push(budgetMeter("Time", Number(data.minutes[0]), Number(data.minutes[1]), `${data.minutes[0]} / ${data.minutes[1]} min`));
      }
      if (Array.isArray(data.actions) && data.actions.length === 2) {
        metrics.push(budgetMeter("Actions", Number(data.actions[0]), Number(data.actions[1]), `${data.actions[0]} / ${data.actions[1]}`));
      }
      if (Array.isArray(data.cost_usd) && data.cost_usd.length === 2) {
        const used = Number(data.cost_usd[0]);
        const max = Number(data.cost_usd[1]);
        metrics.push(budgetMeter("Est. cost", used, max, `$${used.toFixed(2)} / $${max.toFixed(2)}`));
      } else if (data.cost_unavailable) {
        metrics.push(element("p", "muted meta-line", "Cost telemetry unavailable from the active harness."));
      }
      return element("div", "budget-item",
        element("div", "finding-top",
          element("span", "id-pill", clauseId),
          rule?.text ? element("span", "finding-clause", rule.text) : "",
        ),
        ...metrics,
      );
    });
    return element("section", "card budget-card",
      element("div", "section-header",
        element("span", "disclosure-title", icon("gauge", 14), element("h2", "section-title", "Task budget")),
        element("span", "count-pill", String(entries.length)),
      ),
      ...cards,
    );
  }

  function findingsSection(title, reports, isReminderList) {
    const badgeClass = isReminderList ? "count-pill warn" : "count-pill bad";
    const header = element("div", "section-header",
      element("h2", "section-title", title),
      element("span", badgeClass, String(reports.length)),
    );
    const items = reports.map((report) => {
      const btn = element("button", `finding-card${isReminderList ? " reminder" : ""}`,
        icon(isReminderList ? "warning" : "error", 15, "finding-icon"),
        element("span", "finding-body",
          element("span", "finding-top",
            element("span", "id-pill", report.id),
            report.clause ? element("span", "finding-clause", report.clause) : "",
          ),
          element("span", "finding-detail", ...renderInlineCode(report.detail || report.text)),
          report.hint ? element("span", "finding-hint", "Fix: ", ...renderInlineCode(report.hint)) : "",
        ),
        icon("chevron", 14, "finding-chevron"),
      );
      btn.type = "button";
      btn.dataset.action = "report";
      btn.dataset.value = String(report.index);
      return element("li", "", btn);
    });
    return element("section", "section", header, element("ul", "findings-list", ...items));
  }

  function taskActivity(status) {
    const events = status.eventCount === 1 ? "1 event" : `${status.eventCount} events`;
    const formatTime = (value) => new Date(value).toLocaleString();
    const summary = element("summary", "disclosure-summary",
      element("span", "disclosure-title", icon("chevron", 14, "chevron"), icon("activity", 14), element("span", "", "Task activity")),
      element("span", "count-pill", events),
    );
    summary.dataset.activity = "true";

    const testSection = status.testCommands.length
      ? element("div", "rule-detail-group",
        element("span", "rule-detail-label", "Declared test commands"),
        element("ul", "chip-list", ...status.testCommands.map((cmd) => element("li", "code-chip", cmd))))
      : "";

    const historyRows = status.recent.map((entry) => element("li", "history-item",
      element("div", "history-head",
        element("span", `history-dot${entry.allowed ? "" : " blocked"}`),
        element("span", "", `${entry.allowed ? "Reported" : "Blocked"} · ${entry.event}`),
      ),
      element("p", "muted history-meta", `${entry.rules.join(", ")} · ${formatTime(entry.time)}`),
    ));

    const installedHarnesses = (status.harnesses || []).filter((h) => h.installed);
    const harnessSection = installedHarnesses.length
      ? element("div", "rule-detail-group",
        element("span", "rule-detail-label", "Installed agent hooks"),
        element("ul", "chip-list", ...installedHarnesses.map((h) => element("li", "code-chip", h.label))))
      : "";

    const body = element("div", "disclosure-body",
      element("p", "muted meta-line", status.startedAt ? `Started ${formatTime(status.startedAt)}` : `Active task (${events})`),
      harnessSection,
      testSection,
      historyRows.length
        ? element("ul", "history-list", ...historyRows)
        : element("p", "muted meta-line", "No findings recorded by hooks or CLI yet."),
      actionLayout(null, [
        button("Show Output", "output", { compact: true, iconName: "terminal" }),
        button("Set Up Hooks", "init", { compact: true, iconName: "lock" }),
        button("Start New Task", "approve", { compact: true, iconName: "check" }),
      ]),
    );

    const details = element("details", "disclosure-card", summary, body);
    details.dataset.activity = "true";
    details.open = activityExpanded;
    return details;
  }

  function overviewContents(state) {
    const issues = state.reports.filter((report) => !report.reminder);
    const reminders = state.reports.filter((report) => report.reminder);
    const contents = [];

    // Avoid competing primary hero cards while a draft review card is active.
    if (!(state.draft && !state.policy)) {
      contents.push(overviewHero(state, { demoted: Boolean(state.draft) }));
    }

    if (!state.policy && state.folder && !state.restricted && !state.error && !state.missingPython) {
      contents.push(environmentCard(state));
    }
    if (state.status) {
      contents.push(enforcementStrip(state));
    }
    if (state.status?.has_session) {
      const budget = budgetSection(state.status.budgetUsage, state.status.rules);
      if (budget) contents.push(budget);
    }
    if (issues.length) contents.push(findingsSection("Issues", issues, false));
    if (reminders.length) contents.push(findingsSection("Reminders", reminders, true));
    if (state.checkedAt) {
      contents.push(element("p", "muted last-check",
        icon("clock", 13),
        element("span", "", `Last checked ${new Date(state.checkedAt).toLocaleTimeString()}`),
      ));
    }
    if (state.status?.has_session) contents.push(taskActivity(state.status));
    return element("div", "stack", ...contents);
  }

  function ruleBadge(rule, state) {
    const issues = state.reports.filter((report) => report.id === rule.id);
    if (rule.status === "pending_clarification") return { label: "Needs input", tone: "warn" };
    if (rule.status !== "enforced") return { label: "Manual", tone: "" };
    if (!state.status.has_session) return { label: "Awaiting", tone: "accent" };
    if (issues.some((issue) => !issue.reminder)) return { label: "Review", tone: "bad" };
    if (issues.length) return { label: "Reminder", tone: "warn" };
    return { label: "Passing", tone: "good" };
  }

  function ruleRow(rule, state) {
    const badge = ruleBadge(rule, state);
    const kindLabel = rule.kind ? RULE_KINDS[rule.kind] : "";
    const topRow = element("span", "rule-top",
      element("span", "id-pill", rule.id),
      element("span", `pill ${badge.tone}`.trim(), badge.label),
      kindLabel ? element("span", "pill", kindLabel) : "",
    );

    const summary = element("summary", "rule-summary",
      icon("chevron", 14, "chevron"),
      element("span", "rule-summary-content", topRow, element("span", "rule-text", rule.text || rule.id)),
    );
    summary.dataset.rule = rule.id;

    const metaPills = [
      rule.checker ? element("span", "code-chip", rule.checker) : element("span", "pill", "Manual review"),
      rule.response ? element("span", "pill", `on violation: ${rule.response}`) : "",
      rule.origin ? element("span", "pill", rule.origin) : "",
      rule.blocks ? element("span", "pill bad", `Blocked ${rule.blocks}×`) : "",
    ].filter(Boolean);

    const scopeSection = (rule.scope ?? []).length
      ? element("div", "rule-detail-group",
        element("span", "rule-detail-label", "Scope"),
        element("ul", "chip-list", ...rule.scope.map((s) => element("li", "code-chip", s))))
      : "";

    const assumptionsSection = (rule.assumptions ?? []).length
      ? element("div", "rule-detail-group",
        element("span", "rule-detail-label", "Assumptions"),
        ...rule.assumptions.map((a) => element("p", "muted", ...renderInlineCode(a))))
      : "";

    const footer = !rule.origin
      ? element("div", "rule-body-footer",
        button("Open Rule", "rule", { value: rule.id, compact: true, iconName: "fileCode" }))
      : "";

    const details = element("details", "rule-card",
      summary,
      element("div", "rule-body",
        element("div", "rule-meta-grid", ...metaPills),
        scopeSection,
        assumptionsSection,
        footer,
      ),
    );
    details.dataset.rule = rule.id;
    details.open = expanded.has(rule.id);
    return details;
  }

  function rememberExpandedRules() {
    for (const details of panel.querySelectorAll("details[data-rule]")) {
      if (details.open) expanded.add(details.dataset.rule);
      else expanded.delete(details.dataset.rule);
    }
  }

  function refreshRuleList(list, count, state) {
    const needsReview = new Set(state.reports.map((report) => report.id));
    const words = query.toLowerCase().trim().split(/\s+/).filter(Boolean);
    const filtered = state.status.rules.filter((rule) => {
      const haystack = [rule.id, rule.text, rule.checker, rule.kind, rule.origin, ...(rule.scope ?? [])].join(" ").toLowerCase();
      return words.every((word) => haystack.includes(word)) &&
        (ruleFilter === "all" || rule.status !== "enforced" || needsReview.has(rule.id));
    });
    count.textContent = `Showing ${filtered.length} of ${state.status.rules.length} ${state.status.rules.length === 1 ? "rule" : "rules"}`;
    const content = filtered.map((rule) => ruleRow(rule, state));
    if (!content.length) {
      content.push(element("section", "card",
        element("p", "muted", state.status.rules.length ? "No rules match the current filter." : "This policy has no rules yet.")));
    }
    list.replaceChildren(...content);
  }

  function emptyRulesCard(state) {
    let title = "No rules yet";
    let body = "Draft rules from plain English or adapt a starter prompt for this repository.";
    let primary = null;
    let secondary = [];

    if (state.restricted) {
      title = "Workspace is restricted";
      body = "Trust this workspace so Covenant can read and verify your rules.";
      primary = button("Manage Workspace Trust", "trust", { primary: true, iconName: "lock" });
    } else if (!state.folder) {
      title = "No repository open";
      body = "Open a local Git repository folder to create and inspect Covenant rules.";
      primary = button("Open Folder", "openFolder", { primary: true, iconName: "folder" });
    } else if (state.missingPython) {
      title = "Connect Python first";
      body = "Select a Python environment with covenant-agents installed to draft and view rules.";
      primary = button("Select Python", "python", { primary: true, iconName: "terminal" });
      secondary = [button("Open Guide", "tab", { value: "guide", iconName: "fileCode" })];
    } else if (state.error) {
      title = "Unable to load rules";
      body = "Resolve the check issue on Overview to inspect your workspace rules.";
      primary = button("Check Again", "refresh", { primary: true, iconName: "refresh" });
      secondary = [button("Back to Overview", "tab", { value: "overview" })];
    } else if (state.policy) {
      title = "Loading rules…";
      body = "Checking your covenant.yaml rules against this workspace.";
    } else {
      primary = button("Draft Rules", "compile", { primary: true, iconName: "plus" });
      secondary = [button("Starter Prompts", "tab", { value: "guide", scrollTo: "starter-prompts", iconName: "sparkles" })];
    }

    return element("section", "empty-card",
      element("div", "empty-emblem", icon("seal", 22)),
      element("div", "empty-copy", element("h2", "", title), element("p", "muted", body)),
      actionLayout(primary, secondary),
    );
  }

  function protectedPathsCard(protectedEntries) {
    const items = [];
    const excluded = [];
    for (const entry of protectedEntries ?? []) {
      for (const p of entry.paths ?? []) {
        const chip = element("li", "code-chip", p);
        chip.title = `Protected by ${entry.clause}`;
        items.push(chip);
      }
      for (const ex of entry.exclude ?? []) {
        const chip = element("li", "code-chip excluded", ex);
        chip.title = `Excluded from ${entry.clause}`;
        excluded.push(chip);
      }
    }
    if (!items.length) return "";
    const excludedBlock = excluded.length
      ? element("div", "protected-excluded",
        element("span", "rule-detail-label", "Excluded paths"),
        element("ul", "chip-list", ...excluded),
      )
      : "";
    return element("section", "protected-card",
      element("div", "protected-header", icon("lock", 14), element("span", "", "Protected paths")),
      element("ul", "chip-list", ...items),
      excludedBlock,
    );
  }

  function rulesContents(state) {
    if (!state.status) return emptyRulesCard(state);
    const rules = state.status.rules;
    const enforced = rules.filter((rule) => rule.status === "enforced").length;
    const needsReviewSet = new Set(state.reports.map((report) => report.id));
    const reviewCount = rules.filter((rule) => rule.status !== "enforced" || needsReviewSet.has(rule.id)).length;

    const search = element("input", "rule-search");
    search.id = "rule-search";
    search.type = "search";
    search.placeholder = "Search rules, checkers, paths";
    search.value = query;
    search.setAttribute("aria-label", "Search workspace rules");

    const count = element("p", "muted rule-count");
    count.setAttribute("role", "status");
    const list = element("div", "rule-list");

    search.addEventListener("input", () => {
      rememberExpandedRules();
      query = search.value;
      refreshRuleList(list, count, state);
    });
    refreshRuleList(list, count, state);

    const segmented = element("div", "segmented",
      ...[
        ["all", `All (${rules.length})`],
        ["review", `Needs review (${reviewCount})`],
      ].map(([id, label]) => {
        const control = element("button", "filter-btn", label);
        control.type = "button";
        control.dataset.action = "filter";
        control.dataset.value = id;
        control.setAttribute("aria-pressed", String(id === ruleFilter));
        return control;
      }),
    );

    const header = element("div", "section",
      element("div", "section-header",
        element("h2", "section-title", "Workspace rules"),
        element("span", "count-pill", `${enforced} auto`),
      ),
      element("p", "muted meta-line", `${enforced} automatic · ${rules.length - enforced} manual or awaiting input`),
      actionLayout(null, [
        button("Open YAML", "openPolicy", { compact: true, iconName: "fileCode" }),
        button("Add a Rule", "amend", { compact: true, iconName: "plus" }),
      ]),
    );

    return element("div", "stack",
      header,
      protectedPathsCard(state.status.protected),
      element("div", "section",
        element("div", "search-field", icon("search", 14, "search-icon"), search),
        segmented,
        count,
        list,
      ),
    );
  }

  function setupChecklist(state) {
    const pythonReady = isPythonReady(state);
    const hasPolicy = Boolean(state.policy);
    const hasSession = Boolean(state.status?.has_session);
    const { installedAll } = hookSummary(state);

    const pythonDoneDetail = state.pythonPath
      ? `${compactPath(state.pythonPath)}${state.pythonVersion ? ` (v${state.pythonVersion})` : ""}`
      : "Connected";

    const hooksDetail = installedAll.length
      ? `Active hooks: ${installedAll.join(", ")}`
      : "No agent hooks installed yet";

    const steps = [
      {
        title: "Connect Python",
        desc: state.restricted
          ? "Trust this workspace before connecting Python."
          : !state.folder
            ? "Open a local Git repository folder."
            : state.pythonChecking
              ? "Checking configured Python environment…"
              : state.error && !state.missingPython
                ? "Resolve the Python/CLI check error or select another interpreter."
                : "Choose an interpreter with covenant-agents installed.",
        done: pythonReady,
        doneMeta: pythonReady ? pythonDoneDetail : "",
        doneAction: pythonReady
          ? button("Change Python", "python", { compact: true, iconName: "terminal" })
          : null,
        cta: state.restricted
          ? [button("Manage Workspace Trust", "trust", { primary: true, compact: true, iconName: "lock" })]
          : !state.folder
            ? [button("Open Folder", "openFolder", { primary: true, compact: true, iconName: "folder" })]
            : state.pythonChecking
              ? []
              : [button("Select Python", "python", { primary: true, compact: true, iconName: "terminal" })],
      },
      {
        title: "Draft your rules",
        desc: "Write a plain-English instruction, pick a rule pack, or adapt a starter prompt below, then review the YAML.",
        done: hasPolicy,
        doneMeta: "",
        doneAction: null,
        cta: pythonReady ? [button("Draft Rules", "compile", { primary: true, compact: true, iconName: "plus" })] : [],
      },
      {
        title: "Enforce & start task",
        desc: "Install Git and native agent hooks (Claude Code, Cursor, Gemini CLI, Codex CLI, Copilot), or start a task to pin your approved rules and Git baseline.",
        done: hasSession,
        doneMeta: hasPolicy ? hooksDetail : "",
        doneAction: hasSession && pythonReady
          ? button("Set Up Hooks", "init", { compact: true, iconName: "lock" })
          : null,
        cta: pythonReady && hasPolicy
          ? [
            button("Set Up Hooks", "init", { primary: true, compact: true, iconName: "lock" }),
            button("Start Task", "approve", { compact: true, iconName: "check" }),
          ]
          : [],
      },
    ];

    const completed = steps.filter((s) => s.done).length;
    const activeIndex = steps.findIndex((s) => !s.done);

    const fill = element("div", "checklist-progress-fill");
    fill.dataset.progress = String(completed);

    const summary = element("summary", "checklist-summary",
      element("div", "checklist-head",
        element("span", "disclosure-title", icon("chevron", 14, "chevron"), element("span", "", "Set up your workspace")),
        element("span", `count-pill${completed === steps.length ? " good" : ""}`, `${completed} / ${steps.length}`),
      ),
      element("div", "checklist-progress-track", fill),
    );
    summary.dataset.setup = "true";

    const list = element("ol", "checklist-steps", ...steps.map((step, index) => {
      const isActive = index === activeIndex;
      const itemClass = step.done ? "step-item done" : isActive ? "step-item active" : "step-item";
      const marker = element("span", "step-marker", step.done ? icon("check", 12) : String(index + 1));
      const ctaRow = isActive && step.cta.length
        ? element("div", "step-cta", actionLayout(step.cta[0], step.cta.slice(1)))
        : "";
      const doneRow = step.done && (step.doneMeta || step.doneAction)
        ? element("div", "step-done-meta",
          step.doneMeta ? element("span", "muted step-meta-text", step.doneMeta) : "",
          step.doneAction ? element("div", "step-done-action", step.doneAction) : "",
        )
        : "";
      const preHookNote = !step.done && step.doneMeta
        ? element("p", "muted step-meta-text", step.doneMeta)
        : "";
      return element("li", itemClass,
        marker,
        element("div", "step-content",
          element("span", "step-title", step.title),
          !step.done ? element("p", "muted step-desc", step.desc) : "",
          preHookNote,
          doneRow,
          ctaRow,
        ),
      );
    }));

    const details = element("details", "checklist-card", summary, list);
    details.open = guideExpanded ?? completed < steps.length;
    details.dataset.setup = "true";
    return details;
  }

  function promptLibrary(state) {
    const canDraft = isPythonReady(state);
    const cards = (state.starters ?? []).map((starter) => {
      const tags = (starter.tags ?? []).length
        ? element("div", "tag-row", ...starter.tags.map((tag) => element("span", "tag-chip", tag)))
        : "";
      const copyBtn = button("Copy", "copyStarter", {
        value: starter.id, compact: true, iconName: "copy", ariaLabel: `Copy prompt: ${starter.title}`,
      });
      const actions = canDraft
        ? [button("Use Prompt", "draftStarter", { value: starter.id, compact: true, iconName: "plus" }), copyBtn]
        : [copyBtn];
      return element("article", "prompt-card",
        element("div", "prompt-header", element("h3", "", starter.title), tags),
        element("p", "muted", starter.goal),
        element("p", "prompt-quote", starter.instruction),
        actionLayout(null, actions),
      );
    });

    const section = element("section", "section",
      element("div", "section-header",
        element("h2", "section-title", "Starter prompts"),
        element("span", "count-pill", String(cards.length)),
      ),
      element("p", "muted meta-line", "Use a starter to draft rules locally, or copy it for your coding agent."),
      element("div", "prompt-list", ...cards),
    );
    section.id = "starter-prompts";
    return section;
  }

  function packsAndSuggestCard(state) {
    const canDraft = isPythonReady(state);
    const packs = state.rulePacks ?? [];
    const packChips = packs.length
      ? element("div", "pack-grid", ...packs.map((pack) => {
        const chip = element("button", "pack-chip", element("span", "", pack.name));
        chip.type = "button";
        chip.dataset.action = "draftPack";
        chip.dataset.value = pack.name;
        chip.title = `${pack.summary} (${pack.rules.length} rules)`;
        chip.disabled = !canDraft;
        return chip;
      }))
      : "";

    const actions = [];
    if (canDraft) {
      actions.push(button("Browse Rule Packs", "draftPack", { compact: true, iconName: "layers" }));
      if (state.isGitRepo !== false) {
        actions.push(button("Suggest from Git History", "suggest", { compact: true, iconName: "history" }));
      }
    }

    return element("section", "card",
      element("div", "status-copy",
        element("h2", "section-title", "Rule packs & Git history"),
        element("p", "muted", ...renderInlineCode("Start from a built-in rule pack (`--pack`), or analyze your Git history (`covenant suggest`) for recurring risks.")),
      ),
      packChips,
      actions.length ? actionLayout(null, actions) : "",
    );
  }

  function docsAndSettingsCard(state) {
    const docActions = [
      button("Rules & Checkers", "openDocs", { value: "rules", compact: true, iconName: "external" }),
      button("Agent Integrations", "openDocs", { value: "agents", compact: true, iconName: "external" }),
      button("YAML Reference", "openDocs", { value: "yaml", compact: true, iconName: "external" }),
      button("Extension Settings", "openSettings", { compact: true, iconName: "settings" }),
    ];

    return element("section", "card",
      element("div", "section-header",
        element("h2", "section-title", "Docs & settings"),
        element("span", "count-pill", formatCompiler(state.compilerBackend)),
      ),
      element("p", "muted", "Browse every supported rule phrase, checker, and hook configuration, or adjust your compiler backend and save checks."),
      actionLayout(null, docActions),
    );
  }

  function guideContents(state) {
    const agentActions = [];
    if (state.folder && !state.restricted) {
      agentActions.push(button("Copy MCP Setup", "copyMcp", { compact: true, iconName: "copy" }));
    }
    agentActions.push(button("Copy Agent Handoff", "copyHandoff", { compact: true, iconName: "copy" }));

    const integration = element("section", "card",
      element("div", "status-copy",
        element("h2", "section-title", "Use with your coding agent"),
        element("p", "muted", "Copy MCP setup for VS Code, Cursor, Codex, or Gemini CLI, or paste the handoff into chat after starting a task. Git hooks still verify commits and pushes."),
      ),
      actionLayout(null, agentActions),
    );

    return element("div", "stack",
      setupChecklist(state),
      promptLibrary(state),
      packsAndSuggestCard(state),
      integration,
      docsAndSettingsCard(state),
    );
  }

  function renderTabs(state) {
    const reports = state.reports ?? [];
    const issueCount = reports.filter((r) => !r.reminder).length;
    const reminderCount = reports.filter((r) => r.reminder).length;
    const ruleCount = state.status?.rules?.length ?? 0;

    const nav = element("nav", "tabs", ...TAB_ORDER.map((id) => {
      let badge = "";
      if (id === "overview" && issueCount > 0) {
        badge = element("span", "tab-badge bad", String(issueCount));
      } else if (id === "overview" && reminderCount > 0) {
        badge = element("span", "tab-badge warn", String(reminderCount));
      } else if (id === "rules" && ruleCount > 0) {
        badge = element("span", "tab-badge", String(ruleCount));
      }
      const control = element("button", "tab-btn", element("span", "", TABS[id]), badge);
      control.type = "button";
      control.id = `tab-${id}`;
      control.setAttribute("role", "tab");
      control.setAttribute("aria-selected", String(tab === id));
      control.setAttribute("aria-controls", "panel-content");
      control.tabIndex = tab === id ? 0 : -1;
      control.dataset.action = "tab";
      control.dataset.value = id;
      return control;
    }));
    nav.setAttribute("role", "tablist");
    nav.setAttribute("aria-label", "Covenant sections");
    return nav;
  }

  function render() {
    const active = document.activeElement;
    const focus = active?.dataset;
    const restoreSearch = active?.id === "rule-search";
    const selection = restoreSearch ? [active.selectionStart, active.selectionEnd] : [];
    const setup = panel.querySelector("details[data-setup]");
    if (setup) guideExpanded = setup.open;
    const activity = panel.querySelector("details[data-activity]");
    if (activity) activityExpanded = activity.open;
    rememberExpandedRules();

    const switcher = state.canSwitch
      ? element("button", "workspace-switch", icon("switch", 12), element("span", "", "Switch"))
      : "";
    if (switcher) {
      switcher.type = "button";
      switcher.dataset.action = "selectWorkspace";
      switcher.setAttribute("aria-label", "Switch workspace folder");
      switcher.disabled = Boolean(state.busy);
    }

    const settingsBtn = element("button", "header-icon-btn", icon("settings", 14));
    settingsBtn.type = "button";
    settingsBtn.dataset.action = "openSettings";
    settingsBtn.setAttribute("aria-label", "Open Covenant settings");
    settingsBtn.title = "Covenant settings";

    const header = element("header", "workspace-header",
      element("div", "workspace-identity",
        element("span", "workspace-mark", icon("seal", 15)),
        element("span", "workspace-name", state.folder || "Covenant"),
      ),
      element("div", "workspace-actions", switcher, settingsBtn),
    );

    const nav = renderTabs(state);

    const progress = state.busy
      ? element("div", "progress-banner",
        element("div", "progress-row", element("span", "", `${state.busy} in progress…`)),
        element("div", "progress-track", element("div", "progress-bar")),
      )
      : element("p", "visually-hidden", "");
    progress.setAttribute("role", "status");

    let draftNode = "";
    const draftButtons = [];
    if (state.draft) {
      const primaryDraft = state.draft === "ready"
        ? button("Write Rules", "saveDraft", { primary: true, iconName: "check" })
        : null;
      const secondaryDraft = [
        button("Open Draft", "openDraft", { compact: true, iconName: "fileCode" }),
        button("Discard", "discardDraft", { compact: true }),
      ];
      if (primaryDraft) draftButtons.push(primaryDraft);
      draftButtons.push(...secondaryDraft);
      draftNode = element("div", "draft-panel",
        statusCard(
          state.draft === "ready" ? "neutral" : "warning",
          "Rules draft",
          state.draft === "ready" ? "Ready for your review" : "Draft needs changes",
          state.draft === "ready"
            ? "Read the YAML before writing it to your workspace."
            : "Open the draft for details, then revise your instruction.",
          { primary: primaryDraft, secondary: secondaryDraft },
        ),
      );
    }

    const tabContent = element("div", "", {
      overview: overviewContents,
      rules: rulesContents,
      guide: guideContents,
    }[tab](state));
    tabContent.id = "panel-content";
    tabContent.setAttribute("role", "tabpanel");
    tabContent.setAttribute("aria-labelledby", `tab-${tab}`);

    if (state.busy) {
      for (const control of [...tabContent.querySelectorAll("button[data-action]"), ...draftButtons]) {
        if (BUSY_ACTIONS.has(control.dataset.action)) control.disabled = true;
      }
    }

    panel.replaceChildren(header, nav, progress, draftNode, tabContent);

    if (focus?.action) {
      [...panel.querySelectorAll("button[data-action]")]
        .find((control) => control.dataset.action === focus.action && control.dataset.value === focus.value)
        ?.focus();
    }
    if (restoreSearch) {
      const search = document.getElementById("rule-search");
      search?.focus();
      if (search && selection[0] !== null) search.setSelectionRange(...selection);
    }
    if (focus?.activity) panel.querySelector("summary[data-activity]")?.focus();
    if (focus?.setup) panel.querySelector("summary[data-setup]")?.focus();
    if (focus?.rule) {
      [...panel.querySelectorAll("details[data-rule]")]
        .find((details) => details.dataset.rule === focus.rule)
        ?.querySelector("summary")?.focus();
    }
  }

  panel.addEventListener("click", (event) => {
    const target = event.target.closest("button[data-action]");
    if (!target || target.disabled) return;
    const { action, value, scroll } = target.dataset;
    if (action === "tab") {
      if (Object.hasOwn(TABS, value)) {
        tab = value;
        vscode.setState({ tab });
        render();
        if (scroll) {
          document.getElementById(scroll)?.scrollIntoView?.({ behavior: "smooth", block: "start" });
        }
      }
    } else if (action === "filter") {
      ruleFilter = value;
      render();
    } else {
      vscode.postMessage({ action, value, revision, workspaceId });
      if (COPY_ACTIONS.has(action)) {
        markCopied(action, value);
        render();
      }
    }
  });

  panel.addEventListener("keydown", (event) => {
    const target = event.target.closest('button[role="tab"]');
    if (!target) return;
    const currentIndex = TAB_ORDER.indexOf(target.dataset.value);
    if (currentIndex < 0) return;
    let nextIndex = null;
    if (event.key === "ArrowRight") nextIndex = (currentIndex + 1) % TAB_ORDER.length;
    else if (event.key === "ArrowLeft") nextIndex = (currentIndex - 1 + TAB_ORDER.length) % TAB_ORDER.length;
    else if (event.key === "Home") nextIndex = 0;
    else if (event.key === "End") nextIndex = TAB_ORDER.length - 1;
    if (nextIndex === null) return;
    event.preventDefault();
    tab = TAB_ORDER[nextIndex];
    vscode.setState({ tab });
    render();
    panel.querySelector(`#tab-${tab}`)?.focus();
  });

  window.addEventListener("message", ({ data }) => {
    if (data?.type !== "state") return;
    if (workspaceId !== data.workspaceId) {
      panel.replaceChildren();
      expanded.clear();
      guideExpanded = undefined;
      activityExpanded = false;
      query = "";
      ruleFilter = "all";
      copiedKey = null;
    }
    state = data.state;
    workspaceId = data.workspaceId;
    revision = data.revision;
    render();
  });

  vscode.postMessage({ action: "ready" });
})();
