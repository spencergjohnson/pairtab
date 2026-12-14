import {
  listBrowsers,
  rentBrowser,
  claimBrowser,
  loadBrowserUrl,
  LeaseStore,
  GEO_CHECK_URL,
  type Browser,
  type ProfileInfo,
} from "./api";
import { DEFAULT_THEME, THEME_CATALOG, isThemeId } from "./themes";

export function takeLaunchProfile(): string | null {
  const params = new URLSearchParams(window.location.search);
  const raw = (params.get("launch") || "").trim();
  if (!raw) return null;
  params.delete("launch");
  const qs = params.toString();
  const next = `${window.location.pathname}${qs ? `?${qs}` : ""}${window.location.hash}`;
  window.history.replaceState(null, "", next);
  return raw;
}

export function profileMeta(p: ProfileInfo): string {
  const parts: string[] = [];
  if (p.proxy) parts.push(p.proxy);
  const geoBits = [p.geo?.city, p.geo?.timezone].filter(Boolean);
  if (geoBits.length) parts.push(geoBits.join(" · "));
  else if (p.geo?.country_code) parts.push(p.geo.country_code);
  return parts.join(" · ") || "no proxy";
}

export function profileInitials(name: string): string {
  const parts = name
    .split(/[-_\s.]+/)
    .map((p) => p.trim())
    .filter(Boolean);
  if (parts.length >= 2) {
    return (parts[0][0] + parts[1][0]).toUpperCase().slice(0, 2);
  }
  const compact = name.replace(/[^a-zA-Z0-9]/g, "");
  return (compact.slice(0, 2) || "?").toUpperCase();
}


export function profileIconPalette(
  name: string,
  themeId?: string,
): { from: string; to: string; ink: string } {
  const id =
    themeId ??
    (typeof document !== "undefined"
      ? document.documentElement.dataset.theme
      : undefined);
  const palettes = THEME_CATALOG[isThemeId(id) ? id : DEFAULT_THEME].iconPalettes;
  let h = 0;
  for (let i = 0; i < name.length; i++) {
    h = (h * 31 + name.charCodeAt(i)) >>> 0;
  }
  return palettes[h % palettes.length];
}

export type LaunchOpts = {
  proxy?: string;
  clearProxy?: boolean;
};

type LaunchResult = { ok: boolean; error?: string; browserId?: number };


async function claimAndOpen(id: number, go: (path: string) => void): Promise<LaunchResult> {
  try {
    const d = await claimBrowser(id, 7200);
    LeaseStore.set(d.id, d.lease_id, d.expires_at ?? 0);
    go(`/browser/${d.id}`);
    return { ok: true, browserId: d.id };
  } catch (err) {
    go(`/browser/${id}`);
    return { ok: false, error: String(err), browserId: id };
  }
}

export async function launchProfile(
  profile: string,
  browsers: Browser[],
  navigate?: ((path: string) => void) | null,
  opts?: LaunchOpts,
): Promise<LaunchResult> {
  const name = profile.trim();
  if (!name) return { ok: false, error: "empty profile name" };
  const go = (path: string) => navigate?.(path);

  const running = browsers.find((b) => b.profile === name);
  if (running && !opts?.proxy && !opts?.clearProxy) return claimAndOpen(running.id, go);

  try {
    const b = await rentBrowser({
      profile: name,
      ttl: 7200,
      proxy: opts?.clearProxy ? "" : opts?.proxy?.trim() || undefined,
    });
    if (b.lease_id) LeaseStore.set(b.id, b.lease_id, b.expires_at ?? 0);
    // A fresh rent opens the IP check page; the VNC view works even if that fails.
    await loadBrowserUrl(b.id, GEO_CHECK_URL, 60).catch(() => {});
    go(`/browser/${b.id}`);
    return { ok: true, browserId: b.id };
  } catch (err) {
    const msg = String(err);
    if (!msg.includes("409")) return { ok: false, error: msg };
    // Busy: another tab or agent started this profile in the meantime.
    const existing = await listBrowsers()
      .then((d) => d.browsers.find((x) => x.profile === name))
      .catch(() => undefined);
    if (existing) return { ...(await claimAndOpen(existing.id, go)), ok: true };
    return { ok: false, error: `Profile "${name}" is busy but no browser slot was found — try again.` };
  }
}
