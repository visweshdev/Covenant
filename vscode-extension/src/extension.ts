import { randomUUID } from "node:crypto";
import * as fs from "fs";
import * as path from "path";
import * as vscode from "vscode";
import { agentHandoff, hookHarnesses, mcpClients, mcpConfig } from "./agent";
import { CovenantCli, CovenantCliError } from "./cli";
import { preservePolicies, readPolicy, writeDraft } from "./draft";
import { protectingClause } from "./glob";
import { clauseLine, FileAccess, isReminder, locate, message } from "./locate";
import { rulePacks, starters, type RulePack, type Starter } from "./prompts";
import { selectPython, setting } from "./python";
import { Sidebar } from "./sidebar";
import { describeUpdateNotice } from "./update";
import { workspaceRelative } from "./workspace-path";
import type { CompileResult, Decision, HarnessInfo, Report, Status } from "./types";

let output: vscode.OutputChannel;

function localFolders(): vscode.WorkspaceFolder[] {
  return (vscode.workspace.workspaceFolders ?? []).filter((folder) => folder.uri.scheme === "file");
}

function findFolder(selected: string | undefined): vscode.WorkspaceFolder | undefined {
  const folders = localFolders();
  return folders.find((folder) => folder.uri.toString() === selected)
    ?? folders.find((folder) => fs.existsSync(path.join(folder.uri.fsPath, "covenant.yaml")))
    ?? folders[0];
}

function fileAccess(repo: string): FileAccess {
  return {
    read(r) {
      if (workspaceRelative(repo, path.resolve(repo, r)) === undefined) return undefined;
      try {
        return fs.readFileSync(path.join(repo, r), "utf8");
      } catch {
        return undefined;
      }
    },
    list(dir, ext) {
      if (workspaceRelative(repo, path.resolve(repo, dir)) === undefined) return [];
      const out: string[] = [];
      const walk = (d: string, depth: number) => {
        let entries: fs.Dirent[] = [];
        try {
          entries = fs.readdirSync(path.join(repo, d), { withFileTypes: true });
        } catch {
          return;
        }
        for (const e of entries) {
          const child = d ? `${d}/${e.name}` : e.name;
          if (e.isDirectory() && depth < 6 && !["node_modules", ".git", "__pycache__", ".venv"].includes(e.name)) walk(child, depth + 1);
          else if (e.isFile() && e.name.endsWith(ext)) out.push(child);
        }
      };
      walk(dir, 0);
      return out.sort((a, b) => a.length - b.length);
    },
  };
}

function readSmallText(filePath: string): string | undefined {
  try {
    return fs.readFileSync(filePath, "utf8");
  } catch {
    return undefined;
  }
}

function detectLocalEnvironment(repo: string): { isGitRepo: boolean; gitHooksInstalled: boolean; harnesses: HarnessInfo[] } {
  const gitDir = path.join(repo, ".git");
  const isGitRepo = fs.existsSync(gitDir);
  const preCommit = readSmallText(path.join(gitDir, "hooks", "pre-commit"));
  const gitHooksInstalled = Boolean(preCommit && preCommit.includes("Installed by covenant"));

  const specs: { id: string; label: string; config_path: string; files: string[]; dir: string }[] = [
    { id: "claude", label: "Claude Code", config_path: ".claude/settings.local.json", files: [".claude/settings.local.json", ".claude/settings.json"], dir: ".claude" },
    { id: "cursor", label: "Cursor", config_path: ".cursor/hooks.json", files: [".cursor/hooks.json"], dir: ".cursor" },
    { id: "gemini", label: "Gemini CLI", config_path: ".gemini/settings.json", files: [".gemini/settings.json"], dir: ".gemini" },
    { id: "codex", label: "Codex CLI", config_path: ".codex/hooks.json", files: [".codex/hooks.json"], dir: ".codex" },
    { id: "copilot", label: "GitHub Copilot / VS Code", config_path: ".github/hooks/covenant.json", files: [".github/hooks/covenant.json"], dir: ".github" },
  ];

  const harnesses: HarnessInfo[] = specs.map((spec) => {
    const installed = spec.files.some((rel) => {
      const content = readSmallText(path.join(repo, rel));
      return Boolean(content && content.toLowerCase().includes("covenant"));
    });
    const detected = installed || fs.existsSync(path.join(repo, spec.dir));
    return { id: spec.id, label: spec.label, installed, detected, config_path: spec.config_path };
  });

  return { isGitRepo, gitHooksInstalled, harnesses };
}

class ProtectedFiles implements vscode.FileDecorationProvider {
  private readonly changed = new vscode.EventEmitter<undefined>();
  readonly onDidChangeFileDecorations = this.changed.event;
  constructor(private readonly repo: string, private status: () => Status | undefined) {}

  refresh(): void {
    this.changed.fire(undefined);
  }

  dispose(): void { this.changed.dispose(); }

  provideFileDecoration(uri: vscode.Uri): vscode.FileDecoration | undefined {
    const status = this.status();
    if (!status || uri.scheme !== "file") return undefined;
    const r = workspaceRelative(this.repo, uri.fsPath);
    if (!r) return undefined;
    const clause = protectingClause(r, status.protected);
    if (!clause) return undefined;
    const span = status.clauses.find((c) => c.id === clause)?.source_span ?? "";
    return new vscode.FileDecoration("🔒", `Protected by ${clause} (${span}): agents can't delete or overwrite it`);
  }
}

interface ReviewedDraft {
  uri: vscode.Uri;
  content: string;
  yaml: string;
  original?: string;
  writable: boolean;
}

class Controller implements vscode.Disposable {
  readonly cli: CovenantCli;
  readonly diagnostics = vscode.languages.createDiagnosticCollection("covenant");
  readonly statusBar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
  readonly decorations: ProtectedFiles;
  status?: Status;
  preview?: Decision;
  draft?: ReviewedDraft;
  private running?: Promise<void>;
  private again = false;
  private stateWatcher?: vscode.FileSystemWatcher;
  private watchedStateDir?: string;
  private warnedNotInstalled = false;
  private readonly seenUpdateNotices = new Set<string>();
  private readonly resources: vscode.Disposable[] = [];
  private disposed = false;
  private activeAction?: string;
  private error?: string;
  private missingPython?: boolean;
  private pythonChecking = false;
  private pythonVersion?: string;
  private checkedAt?: string;

  constructor(readonly folder: vscode.WorkspaceFolder, readonly sidebar: Sidebar) {
    this.cli = new CovenantCli(this.repo, () => setting(folder, "pythonPath", "python"));
    this.decorations = new ProtectedFiles(this.repo, () => this.status);
    this.statusBar.command = "covenant.rules.focus";
    const covenantWatcher = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(folder, "covenant.yaml"));
    const check = () => void this.refresh();
    covenantWatcher.onDidChange(check);
    covenantWatcher.onDidCreate(check);
    covenantWatcher.onDidDelete(check);
    let timer: NodeJS.Timeout | undefined;
    this.resources.push(
      this.diagnostics, this.statusBar, this.decorations, covenantWatcher,
      vscode.window.registerFileDecorationProvider(this.decorations),
      vscode.workspace.onDidSaveTextDocument((doc) => {
        if (!setting(folder, "checkOnSave", true) || doc.uri.scheme !== "file" || !workspaceRelative(this.repo, doc.uri.fsPath)) return;
        clearTimeout(timer);
        timer = setTimeout(check, 1200);
      }),
      vscode.workspace.onDidChangeConfiguration((event) => {
        if (event.affectsConfiguration("covenant", folder.uri)) check();
      }),
      { dispose: () => clearTimeout(timer) },
    );
  }

  dispose(): void {
    this.disposed = true;
    this.stateWatcher?.dispose();
    for (const resource of this.resources) resource.dispose();
  }

  get isOpen(): boolean { return !this.disposed; }
  get busy(): boolean { return Boolean(this.activeAction); }

  async act(label: string, action: () => Promise<void>): Promise<void> {
    if (this.activeAction) {
      void vscode.window.showInformationMessage(`Covenant is already running “${this.activeAction}”.`);
      return;
    }
    this.activeAction = label;
    this.publish();
    try {
      await action();
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      output.appendLine(detail);
      void this.failure(`${label} failed. ${detail}`);
    } finally {
      this.activeAction = undefined;
      if (this.isOpen) this.publish();
      await this.refresh();
    }
  }

  async failure(message: string): Promise<void> {
    if (!this.isOpen) return;
    const choice = await vscode.window.showErrorMessage(`Covenant: ${message}`, "Show Output");
    if (choice === "Show Output") output.show();
  }

  get repo(): string { return this.folder.uri.fsPath; }

  get covenantPath(): string {
    return path.join(this.repo, "covenant.yaml");
  }

  /** Re-check; calls made while a check is running coalesce into one more run. */
  refresh(): Promise<void> {
    if (this.disposed) return Promise.resolve();
    if (this.running) {
      this.again = true;
      return this.running;
    }
    this.running = this.drainRefreshes().finally(() => { this.running = undefined; });
    return this.running;
  }

  private async drainRefreshes(): Promise<void> {
    do {
      this.again = false;
      await this.doRefresh();
    } while (this.again && !this.disposed);
  }

  private clearPreview(): void {
    this.status = this.preview = this.checkedAt = undefined;
    this.diagnostics.clear();
    this.decorations.refresh();
  }

  publish(): void {
    const localEnv = detectLocalEnvironment(this.repo);
    const offline = setting(this.folder, "offlineCompile", false);
    const compilerBackend = offline ? "offline" : setting<string>(this.folder, "compilerBackend", "auto");
    this.sidebar.update({
      folder: this.folder.name, folderKey: this.folder.uri.toString(), canSwitch: localFolders().length > 1,
      policy: fs.existsSync(this.covenantPath), status: this.status,
      preview: this.preview, error: this.error, missingPython: this.missingPython,
      pythonChecking: this.pythonChecking,
      pythonPath: setting(this.folder, "pythonPath", "python"),
      pythonVersion: this.pythonVersion,
      compilerBackend,
      checkOnSave: setting(this.folder, "checkOnSave", true),
      isGitRepo: localEnv.isGitRepo,
      gitHooksInstalled: localEnv.gitHooksInstalled,
      harnesses: this.status?.harnesses ?? localEnv.harnesses,
      busy: this.activeAction, checkedAt: this.checkedAt, draft: this.draft ? (this.draft.writable ? "ready" : "review") : undefined,
    });
  }

  private async doRefresh(): Promise<void> {
    const hasCovenant = fs.existsSync(this.covenantPath);
    void vscode.commands.executeCommand("setContext", "covenant.hasCovenant", hasCovenant);
    if (!hasCovenant) {
      this.clearPreview();
      this.watchState(undefined);
      this.error = undefined;
      this.missingPython = undefined;
      this.pythonChecking = true;
      this.publish();
      this.statusBar.text = "$(shield) Covenant: set up";
      this.statusBar.tooltip = "Open the Covenant workspace to draft rules or use a starter prompt.";
      this.statusBar.command = "covenant.rules.focus";
      this.statusBar.show();
      const attempt = await this.cli.run(["--version"], 10_000);
      if (!this.isOpen || fs.existsSync(this.covenantPath)) return;
      this.pythonChecking = false;
      if (attempt.code) {
        const error = new CovenantCliError("version", attempt);
        this.missingPython = error.notInstalled;
        this.pythonVersion = undefined;
        this.error = error.message;
        output.appendLine(error.message);
      } else {
        this.pythonVersion = attempt.stdout.trim().replace(/^covenant\s+/i, "") || undefined;
      }
      this.publish();
      return;
    }
    this.statusBar.command = "covenant.rules.focus";
    if (!this.status) {
      this.pythonChecking = true;
      this.publish();
    }
    try {
      const status = await this.cli.json<Status>(["status", "--format", "json"]);
      if (this.disposed) return;
      const preview = status.has_session ? await this.cli.json<Decision>(["check", "--preview"]) : undefined;
      if (this.disposed) return;
      if (!fs.existsSync(this.covenantPath)) {
        this.again = true;
        return;
      }
      this.status = status;
      this.preview = preview;
      this.checkedAt = preview ? new Date().toISOString() : undefined;
      this.pythonChecking = false;
      this.pythonVersion = status.update?.current ?? this.pythonVersion;
      this.warnedNotInstalled = false;
      this.watchState(this.status.state_dir);
      this.notifyUpdate();
    } catch (err) {
      if (this.disposed) return;
      const text = err instanceof Error ? err.message : String(err);
      this.clearPreview();
      this.pythonChecking = false;
      this.error = text;
      this.missingPython = err instanceof CovenantCliError && err.notInstalled;
      this.publish();
      this.statusBar.text = "$(error) Covenant: error";
      this.statusBar.tooltip = text;
      this.statusBar.show();
      if (err instanceof CovenantCliError && err.notInstalled && !this.warnedNotInstalled) {
        this.warnedNotInstalled = true;
        void vscode.window
          .showErrorMessage("Covenant isn't installed for the configured Python.", "Select Python")
          .then((pick) => pick && vscode.commands.executeCommand("covenant.selectPython"));
      }
      output.appendLine(text);
      return;
    }
    this.error = undefined;
    this.missingPython = undefined;
    this.render();
    this.publish();
  }

  private notifyUpdate(): void {
    const notice = describeUpdateNotice(this.status?.update, this.seenUpdateNotices);
    if (!notice) return;
    this.seenUpdateNotices.add(notice.key);
    if (notice.action) {
      void vscode.window.showInformationMessage(notice.message, notice.action).then((pick) => {
        if (pick === notice.action) void vscode.commands.executeCommand("covenant.update");
      });
    } else {
      void vscode.window.showInformationMessage(notice.message);
    }
  }

  private render(): void {
    const status = this.status!;
    const reports = this.preview?.reports ?? [];
    const files = fileAccess(this.repo);
    const byFile = new Map<string, vscode.Diagnostic[]>();
    for (const report of reports) {
      const place = this.reportLocation(report, files);
      const severity = isReminder(report) ? vscode.DiagnosticSeverity.Warning : vscode.DiagnosticSeverity.Error;
      const diag = new vscode.Diagnostic(new vscode.Range(place.line, 0, place.line, 1000), message(report), severity);
      diag.source = "Covenant";
      diag.code = report.violation;
      const list = byFile.get(place.file) ?? [];
      list.push(diag);
      byFile.set(place.file, list);
    }
    this.diagnostics.clear();
    for (const [file, diags] of byFile) this.diagnostics.set(vscode.Uri.file(path.join(this.repo, file)), diags);
    this.decorations.refresh();

    const problems = reports.filter((r) => !isReminder(r));
    const reminders = reports.filter(isReminder);
    const enforced = status.clauses.filter((c) => (c.status ?? "enforced") === "enforced").length;
    if (!status.has_session) {
      this.statusBar.text = "$(debug-pause) Covenant: not started";
      this.statusBar.tooltip = "Approve the rules to start enforcing them.";
    } else if (problems.length) {
      this.statusBar.text = `$(error) Covenant: ${problems.length} issue${problems.length > 1 ? "s" : ""}`;
      this.statusBar.tooltip = problems.map(message).join("\n");
    } else if (status.repo_covenant_changed) {
      this.statusBar.text = "$(warning) Covenant: approve changed rules";
      this.statusBar.tooltip = "covenant.yaml changed since approval; the approved version still applies.";
    } else if (reminders.length) {
      this.statusBar.text = "$(clock) Covenant: tests needed before commit";
      this.statusBar.tooltip = reminders.map(message).join("\n");
    } else {
      this.statusBar.text = `$(pass) Covenant: ${enforced} rules hold`;
      this.statusBar.tooltip = "Every enforced rule holds right now.";
    }
    this.statusBar.show();
  }

  private watchState(stateDir: string | undefined): void {
    if (this.watchedStateDir === stateDir) return;
    this.stateWatcher?.dispose();
    this.stateWatcher = undefined;
    this.watchedStateDir = stateDir;
    if (!stateDir) return;
    const pattern = new vscode.RelativePattern(vscode.Uri.file(stateDir), "*.{jsonl,json}");
    this.stateWatcher = vscode.workspace.createFileSystemWatcher(pattern);
    const onChange = () => void this.refresh();
    this.stateWatcher.onDidChange(onChange);
    this.stateWatcher.onDidCreate(onChange);
    this.stateWatcher.onDidDelete(onChange);
  }

  async openRule(id: string): Promise<void> {
    const doc = await vscode.workspace.openTextDocument(this.covenantPath);
    const line = clauseLine(doc.getText(), id);
    await vscode.window.showTextDocument(doc, { selection: new vscode.Range(line, 0, line, 0) });
  }

  private reportLocation(report: Report, files: FileAccess) {
    const place = locate(report, files, "covenant.yaml");
    if (workspaceRelative(this.repo, path.resolve(this.repo, place.file))) return place;
    return { file: "covenant.yaml", line: clauseLine(files.read("covenant.yaml") ?? "", report.violation) };
  }

  async openViolation(report: Report): Promise<void> {
    const place = this.reportLocation(report, fileAccess(this.repo));
    const uri = vscode.Uri.file(path.join(this.repo, place.file));
    if (!fs.existsSync(uri.fsPath)) {
      void vscode.window.showInformationMessage(message(report));
      return;
    }
    const doc = await vscode.workspace.openTextDocument(uri);
    await vscode.window.showTextDocument(doc, { selection: new vscode.Range(place.line, 0, place.line, 0) });
  }

  async runLogged(title: string, args: string[]): Promise<number> {
    return vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title }, async () => {
      output.appendLine(`\n${this.folder.name}: covenant ${args[0]}`);
      const result = await this.cli.run(args, 900_000);
      output.append(result.stderr);
      output.append(result.stdout);
      return result.code;
    });
  }
}

async function compilerOptions(ctrl: Controller, local = false): Promise<string[] | undefined> {
  if (local || setting(ctrl.folder, "offlineCompile", false)) return ["--offline"];
  const configured = setting<string>(ctrl.folder, "compilerBackend", "auto");
  if (configured === "offline") return ["--offline"];
  if (configured && configured !== "auto") return ["--backend", configured];
  const pick = await vscode.window.showQuickPick([
    { label: "Compile locally", description: "Uses the offline pattern extractor", flags: ["--offline"] },
    { label: "Compile with LLM (auto)", description: "Uses configured API key (Anthropic, OpenAI, Gemini) or installed CLI", flags: [] },
    { label: "OpenAI-compatible API", description: "Uses OPENAI_API_KEY or COVENANT_LLM_BASE_URL", flags: ["--backend", "openai"] },
    { label: "Google Gemini API", description: "Uses GEMINI_API_KEY / GOOGLE_API_KEY", flags: ["--backend", "gemini"] },
    { label: "Anthropic API", description: "Uses ANTHROPIC_API_KEY (requires anthropic extra)", flags: ["--backend", "anthropic"] },
    { label: "Claude Code CLI", description: "Uses your local `claude` login", flags: ["--backend", "claude-code"] },
    { label: "Codex CLI", description: "Uses your local `codex` login", flags: ["--backend", "codex-cli"] },
    { label: "Gemini CLI", description: "Uses your local `gemini` login", flags: ["--backend", "gemini-cli"] },
  ], { title: "Covenant: Choose Compiler", ignoreFocusOut: true });
  return pick?.flags;
}

async function chooseStarter(): Promise<Starter | undefined> {
  const pick = await vscode.window.showQuickPick(starters.map((starter) => ({
    label: starter.title, description: starter.goal, detail: starter.instruction, starter,
  })), { title: "Covenant: Choose Starter Prompt", matchOnDetail: true, matchOnDescription: true });
  return pick?.starter;
}

async function runCompileDraft(
  ctrl: Controller,
  instruction: string,
  compiler: string[],
  packs: string[] = [],
): Promise<void> {
  const packArgs = packs.flatMap((name) => ["--pack", name]);
  const base = ["compile", "--unattended", "--format", "json", ...compiler, ...packArgs];
  const original = readPolicy(ctrl.covenantPath);
  const draft = (answers: string[]) =>
    vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: "Covenant: compiling…" }, () => {
      const args = [...base, "--dry-run", ...answers.flatMap((a) => ["--answer", a])];
      if (instruction) args.push("--", instruction);
      return ctrl.cli.json<CompileResult>(args, 900_000, 3);
    });

  let result = await draft([]);
  // Ask the clarification questions the compiler found (highest impact first, at most three).
  const answers: string[] = [];
  for (const q of result.questions.slice(0, 3)) {
    const items = q.options.map((label, i) => ({ label, description: i === q.default ? "safer default" : undefined, index: i }));
    const pick = await vscode.window.showQuickPick(items, { title: `${q.id}: ${q.text}`, ignoreFocusOut: true });
    if (!pick) return;
    if (pick.index !== q.default) answers.push(`${q.id}=${pick.index + 1}`);
  }
  if (answers.length) result = await draft(answers);

  if (!ctrl.isOpen) return;
  const errors = result.issues.filter((issue) => issue.level === "error");
  const yaml = preservePolicies(result.yaml, original);
  const header = [
    "# Covenant draft for review",
    ...result.issues.map((issue) => `# [${issue.level}] ${issue.clause}: ${issue.message.replace(/\r?\n/g, "\n# ")}`),
    "",
    "",
  ].join("\n");
  ctrl.draft = {
    uri: vscode.Uri.from({ scheme: "covenant-draft", path: `/Covenant draft ${randomUUID().slice(0, 8)}.yaml` }),
    content: header + yaml, yaml, original, writable: errors.length === 0 && result.covenant.clauses.length > 0,
  };
  ctrl.publish();
  await vscode.window.showTextDocument(ctrl.draft.uri, { preview: true, preserveFocus: false });
  if (!ctrl.draft.writable) {
    const guidance = errors.length ? "Fix the errors listed in the draft and try again." : "Add a concrete rule and draft again.";
    void vscode.window.showWarningMessage(`Covenant: ${guidance}`);
  }
}

async function compileCommand(ctrl: Controller, starter?: Starter): Promise<void> {
  const instruction = (await vscode.window.showInputBox({
    title: starter ? `Covenant: ${starter.title}` : "Covenant: Draft Rules",
    prompt: starter ? "Edit this starter to fit your repository" : "Describe the rules your coding agent should follow",
    value: starter?.instruction,
    placeHolder: "Do not change public APIs. Run tests before committing.",
    ignoreFocusOut: true,
  }))?.trim();
  if (!instruction || !ctrl.isOpen) return;
  const compiler = await compilerOptions(ctrl, Boolean(starter));
  if (!compiler || !ctrl.isOpen) return;
  await runCompileDraft(ctrl, instruction, compiler);
}

async function choosePack(name?: string): Promise<RulePack | undefined> {
  if (name) return rulePacks.find((item) => item.name === name);
  const pick = await vscode.window.showQuickPick(
    rulePacks.map((pack) => ({
      label: pack.name,
      description: pack.summary,
      detail: pack.rules.join(" · "),
      pack,
    })),
    { title: "Covenant: Choose a Rule Pack", matchOnDescription: true, matchOnDetail: true, ignoreFocusOut: true },
  );
  return pick?.pack;
}

async function draftPackCommand(ctrl: Controller, packName?: string): Promise<void> {
  const pack = await choosePack(packName);
  if (!pack || !ctrl.isOpen) return;
  const extra = await vscode.window.showInputBox({
    title: `Covenant: ${pack.name} pack`,
    prompt: "Optional extra instruction to combine with this pack (leave blank for pack rules only)",
    placeHolder: "e.g., Fix the login timeout without changing public APIs",
    ignoreFocusOut: true,
  });
  if (extra === undefined || !ctrl.isOpen) return;
  const trimmed = extra.trim();
  const compiler = trimmed ? await compilerOptions(ctrl, true) : ["--offline"];
  if (!compiler || !ctrl.isOpen) return;
  await runCompileDraft(ctrl, trimmed, compiler, [pack.name]);
}

function parseSuggestions(stdout: string): { rule: string; detail: string }[] {
  const items: { rule: string; detail: string }[] = [];
  for (const line of stdout.split(/\r?\n/)) {
    const match = /^\s*\d+\.\s+(.+?)\s{2,}\((.+)\)\s*$/.exec(line);
    if (match) items.push({ rule: match[1].trim(), detail: match[2].trim() });
  }
  return items;
}

async function suggestCommand(ctrl: Controller): Promise<void> {
  const result = await vscode.window.withProgress(
    { location: vscode.ProgressLocation.Notification, title: "Covenant: analyzing Git history…" },
    () => ctrl.cli.run(["suggest"], 120_000),
  );
  output.appendLine(`\n${ctrl.folder.name}: covenant suggest`);
  if (result.stdout) output.appendLine(result.stdout.trimEnd());
  if (result.stderr) output.appendLine(result.stderr.trimEnd());
  if (!ctrl.isOpen) return;
  if (result.code !== 0) {
    void ctrl.failure("Could not analyze Git history. See the Covenant output.");
    return;
  }
  const suggestions = parseSuggestions(result.stdout);
  if (!suggestions.length) {
    const choice = await vscode.window.showInformationMessage(
      "No warning signs found in this repository's Git history. Try a rule pack to get started.",
      "Browse Rule Packs",
      "Show Output",
    );
    if (choice === "Browse Rule Packs" && ctrl.isOpen) await draftPackCommand(ctrl);
    else if (choice === "Show Output") output.show();
    return;
  }
  const picked = await vscode.window.showQuickPick(
    suggestions.map((item) => ({ label: item.rule, description: item.detail, picked: true, item })),
    { title: "Covenant: Suggested Rules from Git History", canPickMany: true, ignoreFocusOut: true },
  );
  if (!picked?.length || !ctrl.isOpen) return;
  const instruction = picked.map((entry) => entry.item.rule).join(". ") + ".";
  await runCompileDraft(ctrl, instruction, ["--offline"]);
}

async function saveDraft(ctrl: Controller): Promise<void> {
  const draft = ctrl.draft;
  if (!draft?.writable) return;
  if (draft.original !== undefined) {
    const choice = await vscode.window.showWarningMessage("Replace covenant.yaml with the reviewed draft?",
      { modal: true, detail: ctrl.folder.name }, "Replace Rules");
    if (choice !== "Replace Rules" || !ctrl.isOpen || ctrl.draft !== draft) return;
  }
  if (vscode.workspace.textDocuments.some((document) => document.uri.fsPath === ctrl.covenantPath && document.isDirty)) {
    throw new Error("Save or discard the unsaved changes in covenant.yaml before writing a draft.");
  }
  writeDraft(ctrl.covenantPath, draft.yaml, draft.original);
  ctrl.draft = undefined;
  await vscode.window.showTextDocument(vscode.Uri.file(ctrl.covenantPath));
  void vscode.window.showInformationMessage("Covenant rules saved to covenant.yaml.");
}

async function amendCommand(ctrl: Controller): Promise<void> {
  if (!fs.existsSync(ctrl.covenantPath)) {
    void vscode.window.showWarningMessage("Create covenant.yaml before adding a rule.");
    return;
  }
  const instruction = await vscode.window.showInputBox({
    title: "Covenant: add a rule to the current task",
    prompt: "An extra instruction; the rules it adds apply from now on",
    placeHolder: "Also don't touch config/",
    ignoreFocusOut: true,
  });
  if (!instruction || !ctrl.isOpen) return;
  const compiler = await compilerOptions(ctrl);
  if (!compiler || !ctrl.isOpen) return;
  const base = ["amend", "--unattended", ...compiler];
  const draft = await vscode.window.withProgress(
    { location: vscode.ProgressLocation.Notification, title: "Covenant: compiling…" },
    () => ctrl.cli.run([...base, "--dry-run", "--", instruction], 900_000),
  );
  output.append(draft.stderr);
  if (draft.code !== 0) {
    void vscode.window.showErrorMessage("Covenant couldn't compile that instruction; see the Covenant output.");
    output.show();
    return;
  }
  const rules = draft.stderr.slice(draft.stderr.indexOf("New rules:"));
  const choice = await vscode.window.showInformationMessage(
    "Add these rules to covenant.yaml and approve them?",
    { modal: true, detail: rules },
    "Add",
  );
  if (choice !== "Add" || !ctrl.isOpen) return;
  const code = await ctrl.runLogged("Covenant: adding rules…", [...base, "--yes", "--", instruction]);
  if (code !== 0) {
    void vscode.window.showErrorMessage("Covenant couldn't add the rules; see the Covenant output.");
    output.show();
  }
  await ctrl.refresh();
}

/** What `activate` returns: read-only state, for tests and other extensions. */
export interface CovenantApi {
  refresh(): Promise<void>;
  state(): { status?: Status; preview?: Decision; statusBar: string; protectedBy(relPath: string): string | undefined };
}

export function activate(context: vscode.ExtensionContext): CovenantApi {
  output = vscode.window.createOutputChannel("Covenant");
  const sidebar = new Sidebar(context.extensionUri);
  let controller: Controller | undefined;
  const rebind = () => {
    const folder = vscode.workspace.isTrusted ? findFolder(context.workspaceState.get<string>("selectedFolder")) : undefined;
    if (folder && folder.uri.toString() === controller?.folder.uri.toString()) {
      controller.publish();
      return;
    }
    controller?.dispose();
    controller = undefined;
    if (!folder) {
      sidebar.update({ restricted: !vscode.workspace.isTrusted });
      void vscode.commands.executeCommand("setContext", "covenant.hasCovenant", false);
      return;
    }
    controller = new Controller(folder, sidebar);
    controller.publish();
    void controller.refresh();
  };

  function register<A extends unknown[]>(id: string, run: (ctrl: Controller, ...args: A) => unknown): vscode.Disposable {
    return vscode.commands.registerCommand(id, (...args: A) => {
      if (controller) return run(controller, ...args);
      return vscode.window.showInformationMessage(vscode.workspace.isTrusted
        ? "Open a local repository folder to use Covenant."
        : "Trust this workspace to run Covenant.");
    });
  }

  context.subscriptions.push(
    output,
    vscode.workspace.registerTextDocumentContentProvider("covenant-draft", {
      provideTextDocumentContent(uri) {
        const draft = controller?.draft;
        return draft?.uri.toString() === uri.toString() ? draft.content : "";
      },
    }),
    { dispose: () => controller?.dispose() },
    vscode.workspace.onDidChangeWorkspaceFolders(rebind),
    vscode.workspace.onDidGrantWorkspaceTrust(rebind),
    register("covenant.selectWorkspace", async (ctrl) => {
      if (ctrl.busy) return;
      const folders = localFolders();
      if (folders.length < 2) return;
      const selected = await vscode.window.showQuickPick(folders.map((folder) => ({
        label: folder.name,
        description: folder.uri.toString() === ctrl.folder.uri.toString() ? "Current folder" : undefined,
        detail: folder.uri.fsPath,
        folder,
      })), { title: "Covenant: Select Workspace Folder", matchOnDetail: true });
      if (!selected || !ctrl.isOpen || ctrl.busy) return;
      await context.workspaceState.update("selectedFolder", selected.folder.uri.toString());
      rebind();
    }),
    vscode.window.registerWebviewViewProvider("covenant.rules", sidebar),
    register("covenant.refresh", (ctrl) => ctrl.refresh()),
    register("covenant.openPolicy", (ctrl) => vscode.window.showTextDocument(vscode.Uri.file(ctrl.covenantPath))),
    register("covenant.openRule", (ctrl, id: string) => ctrl.openRule(id)),
    register("covenant.openViolation", (ctrl, report: Report) => ctrl.openViolation(report)),
    register("covenant.compile", (ctrl) => ctrl.act("Draft rules", () => compileCommand(ctrl))),
    register("covenant.draftStarter", (ctrl, id?: string) => ctrl.act("Draft starter rules", async () => {
      const starter = id === undefined ? await chooseStarter() : starters.find((item) => item.id === id);
      if (starter && ctrl.isOpen) await compileCommand(ctrl, starter);
    })),
    register("covenant.draftPack", (ctrl, name?: string) => ctrl.act("Draft pack rules", () => draftPackCommand(ctrl, name))),
    register("covenant.suggest", (ctrl) => ctrl.act("Suggest rules", () => suggestCommand(ctrl))),
    vscode.commands.registerCommand("covenant.openSettings", () =>
      vscode.commands.executeCommand("workbench.action.openSettings", "@ext:covenant.covenant"),
    ),
    register("covenant.openDraft", (ctrl) => ctrl.draft && vscode.window.showTextDocument(ctrl.draft.uri, { preview: true })),
    register("covenant.saveDraft", (ctrl) => ctrl.act("Write rules", () => saveDraft(ctrl))),
    register("covenant.discardDraft", (ctrl) => {
      if (ctrl.busy) return;
      ctrl.draft = undefined;
      ctrl.publish();
    }),
    register("covenant.amend", (ctrl) => ctrl.act("Add a rule", () => amendCommand(ctrl))),
    register("covenant.copyMcp", async (ctrl) => {
      const pick = await vscode.window.showQuickPick(
        mcpClients.map((client) => ({ label: client.label, detail: client.file, client })),
        { title: "Covenant: Copy MCP Setup", placeHolder: ctrl.folder.name },
      );
      if (!pick || !ctrl.isOpen) return;
      const python = setting(ctrl.folder, "pythonPath", "python");
      await vscode.env.clipboard.writeText(mcpConfig(pick.client.id, python, ctrl.repo));
      void vscode.window.showInformationMessage(`Covenant MCP setup copied. Merge it into ${pick.client.file}.`);
    }),
    vscode.commands.registerCommand("covenant.copyHandoff", async () => {
      await vscode.env.clipboard.writeText(agentHandoff);
      void vscode.window.showInformationMessage("Covenant agent handoff copied.");
    }),
    register("covenant.selectPython", async (ctrl) => {
      if ((await selectPython(ctrl.folder)) === "unchanged") await ctrl.refresh();
    }),
    register("covenant.update", (ctrl) => ctrl.act("Check for updates", async () => {
      const result = await ctrl.cli.run(["update"], 180_000);
      const summary = (result.stdout || result.stderr).trim().split(/\r?\n/).pop() || "Update check finished.";
      output.appendLine(summary);
      if (result.code === 0) void vscode.window.showInformationMessage(summary);
      else void ctrl.failure(summary);
    })),
    vscode.commands.registerCommand("covenant.showLog", () => output.show()),
    vscode.commands.registerCommand("covenant.copyStarter", async (id?: string) => {
      const starter = id === undefined ? await chooseStarter() : starters.find((item) => item.id === id);
      if (!starter) return;
      await vscode.env.clipboard.writeText(starter.instruction);
      void vscode.window.showInformationMessage("Covenant starter prompt copied.");
    }),
    vscode.commands.registerCommand("covenant.copyInstall", async () => {
      await vscode.env.clipboard.writeText("python -m pip install covenant-agents");
      void vscode.window.showInformationMessage("Covenant install command copied.");
    }),
    register("covenant.runTests", (ctrl) => ctrl.act("Run tests", async () => {
      const code = await ctrl.runLogged("Covenant: running tests…", ["test"]);
      if (code === 0) {
        void vscode.window.showInformationMessage("Covenant recorded a passing test run. Use Check Now to review the remaining rules.");
      } else {
        void ctrl.failure("The test run did not complete successfully.");
      }
    })),
    register("covenant.approve", (ctrl) => ctrl.act("Start task", async () => {
      const choice = await vscode.window.showWarningMessage(
        "Approve covenant.yaml as it is now and start a new task?",
        { modal: true, detail: "This pins the current rules and baseline commit, snapshots protected data, and clears this task's event history." },
        "Approve",
      );
      if (choice !== "Approve" || !ctrl.isOpen) return;
      const code = await ctrl.runLogged("Covenant: approving…", ["start"]);
      if (code === 0) void vscode.window.showInformationMessage("Covenant task started.");
      else void ctrl.failure("The task could not start.");
    })),
    register("covenant.init", (ctrl) => ctrl.act("Set up hooks", async () => {
      const setup = await vscode.window.showQuickPick([
        { label: "Git hooks + all supported agent hooks (Recommended)", description: "Covers Copilot, Claude Code, Cursor, Gemini CLI, and Codex CLI so no agent slips through", mode: "all" as const },
        { label: "Git hooks + auto-detected agent hooks", description: "Installs Git hooks and native hooks for detected agents in this workspace", mode: "auto" as const },
        { label: "Choose specific agent harnesses…", description: "Select which agent hooks to install alongside Git hooks", mode: "pick" as const },
        { label: "Git hooks only", description: "Checks commits and pushes in this repository", mode: "git" as const },
      ], { title: "Covenant: Set Up Hooks and Start Task", ignoreFocusOut: true });
      if (!setup || !ctrl.isOpen) return;
      let args: string[];
      if (setup.mode === "git") {
        args = ["init", "--harness", "none"];
      } else if (setup.mode === "all") {
        args = ["init", "--local", "--harness", "all"];
      } else if (setup.mode === "auto") {
        args = ["init", "--local"];
      } else {
        const picked = await vscode.window.showQuickPick(
          hookHarnesses.map((h) => ({ label: h.label, detail: h.file, id: h.id, picked: h.id === "copilot" })),
          { title: "Covenant: Select Agent Harnesses", canPickMany: true, ignoreFocusOut: true },
        );
        if (!picked || !ctrl.isOpen) return;
        args = picked.length
          ? ["init", "--local", ...picked.flatMap((p) => ["--harness", p.id])]
          : ["init", "--harness", "none"];
      }
      const code = await ctrl.runLogged("Covenant: setting up hooks…", args);
      if (code !== 0) void ctrl.failure("Repository setup failed.");
      else void vscode.window.showInformationMessage("Covenant task started. See the output for hook setup details.");
    })),
    register("covenant.uninstall", (ctrl) => ctrl.act("Uninstall hooks", async () => {
      const choice = await vscode.window.showWarningMessage(
        "Uninstall Covenant hooks from this repository?",
        {
          modal: true,
          detail:
            "This removes Covenant's Git and agent hooks and stops the background daemon. " +
            "covenant.yaml and your own hooks and settings are kept. " +
            "\"Uninstall and Delete History\" also permanently deletes this repository's Covenant state and history.",
        },
        "Uninstall",
        "Uninstall and Delete History",
      );
      if (!choice || !ctrl.isOpen) return;
      const purge = choice === "Uninstall and Delete History";
      const args = purge ? ["uninstall", "--purge"] : ["uninstall"];
      const code = await ctrl.runLogged(
        purge ? "Covenant: uninstalling hooks and history…" : "Covenant: uninstalling hooks…",
        args,
      );
      if (code === 0) {
        void vscode.window.showInformationMessage(
          purge
            ? "Covenant finished uninstalling hooks and removing history. See the output for details."
            : "Covenant finished uninstalling hooks. See the output for details.",
        );
      } else {
        void ctrl.failure("Uninstall did not complete successfully.");
      }
    })),
  );

  rebind();
  return {
    refresh: () => controller?.refresh() ?? Promise.resolve(),
    state: () => ({
      status: controller?.status,
      preview: controller?.preview,
      statusBar: controller?.statusBar.text ?? "",
      protectedBy: (relPath: string) => controller?.status && protectingClause(relPath, controller.status.protected),
    }),
  };
}

export function deactivate(): void {}
