import type { SessionExport } from "../../api";

export type CookieRow = SessionExport["cookies"][number];

export type CookieSnap = {
  name: string;
  value: string;
  domain?: string;
  path?: string;
};

export type CookieDiffBadge = "sent" | "changed" | "removed";


export type CookieDiffRow = {
  name: string;
  extraValue: string | null;
  endValue: string | null;
  domain: string;
  badges: CookieDiffBadge[];
};

export function asCookieHeader(cookies: Array<{ name?: string; value?: string | null }>): string {
  return cookies.filter((c) => c.name).map((c) => `${c.name}=${c.value ?? ""}`).join("; ");
}

function byName(list: CookieSnap[] | null | undefined): Map<string, CookieSnap> {
  const m = new Map<string, CookieSnap>();
  for (const c of list || []) if (c?.name && !m.has(c.name)) m.set(c.name, c);
  return m;
}

export function cookieDiffRows(
  sent: CookieSnap[] | null | undefined,
  session: CookieSnap[] | null | undefined,
): CookieDiffRow[] {
  const sentBy = byName(sent);
  const endBy = byName(session);
  const names = new Set([...sentBy.keys(), ...endBy.keys()]);
  return [...names].sort((a, b) => a.localeCompare(b)).map((name) => {
    const extra = sentBy.get(name);
    const end = endBy.get(name);
    const badges: CookieDiffBadge[] = [];
    if (extra) badges.push("sent");
    if (extra && end && extra.value !== end.value) badges.push("changed");
    if (extra && !end) badges.push("removed");
    return {
      name,
      extraValue: extra?.value ?? null,
      endValue: end?.value ?? null,
      domain: end?.domain || extra?.domain || "",
      badges,
    };
  });
}

export function extraChangedCount(rows: CookieDiffRow[]): number {
  return rows.filter((r) => r.badges.includes("changed")).length;
}
