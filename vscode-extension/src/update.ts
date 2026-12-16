import type { UpdateInfo } from "./types";

export interface UpdateNotice {
  key: string;
  kind: "updated" | "available";
  message: string;
  action?: string;
}

function parseRelease(raw: string): number[] | undefined {
  const m = raw.trim().match(/^v?(\d+(?:\.\d+)*)(?:\.post(\d+))?$/i);
  if (!m) return undefined;
  const parts = m[1].split(".").map((n) => Number.parseInt(n, 10));
  while (parts.length > 1 && parts[parts.length - 1] === 0) parts.pop();
  parts.push(m[2] !== undefined ? Number.parseInt(m[2], 10) : -1);
  return parts;
}

export function isNewerVersion(candidate: string, current: string): boolean {
  const a = parseRelease(candidate);
  const b = parseRelease(current);
  if (!a || !b) return false;
  const aRel = a.slice(0, -1);
  const bRel = b.slice(0, -1);
  const len = Math.max(aRel.length, bRel.length);
  for (let i = 0; i < len; i += 1) {
    const diff = (aRel[i] ?? 0) - (bRel[i] ?? 0);
    if (diff !== 0) return diff > 0;
  }
  return a[a.length - 1] > b[b.length - 1];
}

export function describeUpdateNotice(info: UpdateInfo | undefined, seen: ReadonlySet<string>): UpdateNotice | undefined {
  if (!info) return undefined;

  if (info.updated_from && info.updated_from !== info.current) {
    const key = `updated:${info.updated_from}->${info.current}`;
    if (!seen.has(key)) {
      return {
        key,
        kind: "updated",
        message: `Covenant CLI updated from ${info.updated_from} to ${info.current}.`,
      };
    }
  }

  if (
    info.latest
    && !info.auto_update
    && info.install_method !== "editable"
    && isNewerVersion(info.latest, info.current)
  ) {
    const key = `available:${info.latest}`;
    if (!seen.has(key)) {
      return {
        key,
        kind: "available",
        message: `Covenant CLI ${info.latest} is available (you have ${info.current}).`,
        action: info.install_method === "external" ? undefined : "Update Now",
      };
    }
  }

  return undefined;
}
