import * as vscode from "vscode";
import { discoverPythonInterpreters, sourceLabel, type DiscoveredPython } from "./python-discovery";

export function setting<T>(folder: vscode.WorkspaceFolder, key: string, fallback: T): T {
  return vscode.workspace.getConfiguration("covenant", folder.uri).get(key, fallback);
}

interface PythonQuickPickItem extends vscode.QuickPickItem {
  value?: string;
}

function toQuickPickItem(item: DiscoveredPython): PythonQuickPickItem {
  const icon = item.hasCovenant ? "$(check) " : "";
  const version = item.version ? ` (${item.version})` : "";
  const tags: string[] = [];
  if (item.isCurrent) tags.push("Current");
  if (item.hasCovenant) tags.push("Covenant installed");
  else if (!item.runnable) tags.push("Not found");
  else tags.push("No covenant-agents");
  return {
    label: `${icon}${sourceLabel(item.source)}${version}`,
    description: tags.join(" · "),
    detail: item.executable,
    value: item.value,
  };
}

export async function selectPython(folder: vscode.WorkspaceFolder): Promise<"updated" | "unchanged" | "cancelled"> {
  const config = vscode.workspace.getConfiguration("covenant", folder.uri);
  const current = config.get("pythonPath", "python");
  const discovered = await vscode.window.withProgress(
    { location: vscode.ProgressLocation.Window, title: "Covenant: Detecting Python environments…" },
    () => discoverPythonInterpreters(folder.uri.fsPath, current),
  );
  const items: PythonQuickPickItem[] = [
    ...discovered.map(toQuickPickItem),
    { label: "$(folder-opened) Browse for Python…", description: "Choose a Python executable manually", value: undefined },
  ];
  const choice = await vscode.window.showQuickPick(items, {
    title: "Covenant: Select Python",
    placeHolder: "Choose a Python environment that has Covenant installed",
    matchOnDescription: true,
    matchOnDetail: true,
  });
  if (!choice) return "cancelled";
  const interpreter = choice.value ?? (await vscode.window.showOpenDialog({
    title: "Select Python executable",
    defaultUri: folder.uri,
    openLabel: "Select Python",
    canSelectMany: false,
  }))?.[0]?.fsPath;
  if (!interpreter) return "cancelled";
  if (interpreter !== current) {
    await config.update("pythonPath", interpreter, vscode.ConfigurationTarget.WorkspaceFolder);
    return "updated";
  }
  return "unchanged";
}
