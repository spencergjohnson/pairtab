import type { ConnectionPath } from "./connectionPath";

export interface BrowserGeo {
  ip?: string;
  city?: string;
  region?: string;
  country_code?: string;
  timezone?: string;
  latitude?: number;
  longitude?: number;
  locale?: string;
  /** Geolocation API accuracy in meters. */
  accuracy?: number;
  proxy_geo_stale?: boolean;
}

interface BrowserAttention {
  kind: string;
  message?: string;
  since?: number;
  action?: string;
}

export interface Browser {
  id: number;
  container_name: string;
  profile: string | null;

  proxy?: string | null;
  geo?: BrowserGeo | null;
  state: string;
  leased: boolean;
  leased_by: string | null;
  expires_at: number | null;
  ttl: number | null;
  revoked: boolean;
  created_at: number;
  base: string;
  attention?: BrowserAttention | null;
  connection_path?: ConnectionPath | null;
}

export interface PoolStats {
  total: number;
  available: number;
  leased: number;
  pending?: number;
  failed?: number;
}

interface FleetEvent {
  browsers?: Browser[];
  pool?: PoolStats;
  [k: string]: unknown;
}

export interface SessionExport {
  cookies: Array<{
    name: string;
    value: string;
    domain: string;
    path: string;
    expires: number | null;
    secure: boolean;
    httpOnly: boolean;
    sameSite?: string | null;
  }>;
  proxy: string | null;
  profile: string | null;
}

export interface ProfileInfo {
  name: string;
  proxy?: string | null;
  geo?: { city?: string | null; timezone?: string | null; country_code?: string | null } | null;
  /** Human / Agent tab; human when missing. */
  label?: "human" | "agent" | null;
}

export type StagedFile = { name: string; size: number };
type StagedFilesResponse = { files: StagedFile[]; chooser_pending?: boolean; uploaded?: StagedFile };

type CookieRef = { name: string; value: string; domain?: string; path?: string };

export interface NetworkRequestSummary {
  request_id: string;
  method: string;
  url: string;

  page_url?: string | null;
  resource_type?: string | null;
  mime_type?: string | null;
  status?: number | null;
  error_text?: string | null;
  wall_time?: number | null;
  has_response_body?: boolean;
  /** `page` marks a page row: no body, keys the page's screenshots. */
  source?: string | null;

  match_in?: string[] | null;
}

export interface NetworkRequestDetail {
  request_id: string;
  method?: string | null;
  url?: string | null;
  page_url?: string | null;
  resource_type?: string | null;
  status?: number | null;
  error_text?: string | null;
  wall_time?: number | null;
  headers: Record<string, string>;
  response_headers?: Record<string, string>;
  post_data?: string | null;
  mime_type?: string | null;
  response_body?: string | null;
  has_response_body?: boolean;
  response_body_base64?: boolean;

  cookies_sent?: CookieRef[] | null;
}

interface NetworkListResponse {
  requests: NetworkRequestSummary[];
  capturing: boolean;
  count: number;
}

export interface NetworkExport {
  request_id: string;
  method: string;
  url: string;
  page_url?: string | null;
  proxy: string | null;
  profile: string | null;
  template: Record<string, unknown>;
  content: Record<string, unknown>;
}

export interface AutosaveInfo {
  path: string;
  at: number;
  relative?: string;
}

export interface RecordingSummary {
  relative: string;
  path: string;
  profile?: string | null;
  created_at?: number | null;
  finished_at?: string | null;
  request_count: number;
  cookie_count: number;
  proxy?: string | null;
  bytes?: number | null;
}

export type RecordingsUsage = {
  total_bytes: number;
  count: number;
  by_profile: Array<{ profile: string; bytes: number; count: number }>;
};

export type RecordingScreenshotIndex = {
  request_id: string;
  url?: string;
  viewport?: string | null;
  full?: string | null;
  has_viewport?: boolean;
  has_full?: boolean;
  wall_time?: number | null;
};

export interface RecordingDetail extends RecordingSummary {
  session?: {
    profile?: string | null;
    proxy?: string | null;
    cookie_count?: number;
  };
  network?: { version?: number; count?: number; requests?: NetworkRequestSummary[] };
  screenshots?: RecordingScreenshotIndex[];
}


export const RECORD_KNOBS = [
  "PAIRTAB_RECORD_SCREENSHOTS",
  "PAIRTAB_RECORD_FULLPAGE",
] as const;

export type RecordKnob = (typeof RECORD_KNOBS)[number];

export type SettingsPayload = {
  PAIRTAB_POOL_IDLE_SECONDS: string;
  PAIRTAB_POOL_AGENT_IDLE_SECONDS: string;
  chrome_version?: string | null;
  driver?: string | null;
  driver_version?: string | null;
} & Partial<Record<RecordKnob, boolean>>;

type SettingsUpdate = {
  PAIRTAB_POOL_IDLE_SECONDS?: string;
  PAIRTAB_POOL_AGENT_IDLE_SECONDS?: string;
} & Partial<Record<RecordKnob, boolean>>;

export const GEO_CHECK_URL = "https://browserleaks.com/ip";

export const GEO_TEST_URL = "https://browserleaks.com/geo";

/** Attention kinds that unlock assist-mode VNC (no Take Over). */
export function isAssistAttention(att?: BrowserAttention | null): boolean {
  return ["captcha", "google_sorry", "recaptcha", "recaptcha_v2", "recaptcha_v3"].includes(att?.kind ?? "");
}


export function isGoogleCaptcha(att?: BrowserAttention | null): boolean {
  const kind = att?.kind ?? "";
  return kind === "google_sorry" || kind.startsWith("recaptcha");
}

/** Document navigation or HTML mime (matches server html=1). */
export function isHtmlNetworkRow(row: { resource_type?: string | null; mime_type?: string | null }): boolean {
  return row.resource_type === "Document" || /html/i.test(row.mime_type || "");
}

// sessionStorage: a second tab on the same browser is view-only.
interface StoredLease {
  leaseId: string;
  expiresAt: number;
}

const leaseKey = (browserId: number) => `bf-lease-${browserId}`;

export const LeaseStore = {
  get(browserId: number): StoredLease | null {
    try {
      return JSON.parse(sessionStorage.getItem(leaseKey(browserId)) ?? "null");
    } catch {
      return null;
    }
  },
  set(browserId: number, leaseId: string, expiresAt: number): void {
    sessionStorage.setItem(leaseKey(browserId), JSON.stringify({ leaseId, expiresAt }));
  },
  clear(browserId: number): void {
    sessionStorage.removeItem(leaseKey(browserId));
  },
};

const TOKEN_KEY = "pairtab.apiToken";

function readToken(): string {
  if (typeof window === "undefined") return "";
  const url = new URL(window.location.href);
  const fromUrl = url.searchParams.get("token");
  if (fromUrl) {
    sessionStorage.setItem(TOKEN_KEY, fromUrl);
    // Keep the token out of history, bookmarks and Referer.
    url.searchParams.delete("token");
    window.history.replaceState(window.history.state, "", url.toString());
  }
  return sessionStorage.getItem(TOKEN_KEY) ?? "";
}

let apiToken = readToken();


export function tokenHeaders(): Record<string, string> {
  return apiToken ? { "X-Pairtab-Token": apiToken } : {};
}


export function withToken(url: string): string {
  if (!apiToken) return url;
  return `${url}${url.includes("?") ? "&" : "?"}token=${encodeURIComponent(apiToken)}`;
}

let asking = false;

function askForToken(): void {
  if (asking || typeof window === "undefined") return;
  asking = true;
  const t = window.prompt("This Pairtab server needs its API token (PAIRTAB_API_TOKEN):");
  if (t && t.trim()) {
    apiToken = t.trim();
    sessionStorage.setItem(TOKEN_KEY, apiToken);
    window.location.reload();
    return;
  }
  asking = false;
}

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

type Req = Omit<RequestInit, "body"> & {
  body?: BodyInit;

  json?: unknown;

  browser?: number;
  query?: Record<string, string | number | boolean | null | undefined>;
  timeoutMs?: number;

  bareMessage?: boolean;
};

async function send(path: string, label: string, o: Req = {}): Promise<Response> {
  const { json, browser, query, timeoutMs, bareMessage, ...init } = o;
  const headers = new Headers(init.headers);
  for (const [k, v] of Object.entries(tokenHeaders())) headers.set(k, v);
  if (json !== undefined) {
    headers.set("content-type", "application/json");
    init.body = JSON.stringify(json);
  }
  let url = path;
  if (browser != null) {
    const lease = LeaseStore.get(browser);
    if (lease) headers.set("Authorization", `Bearer ${lease.leaseId}`);
    url = `/v1/browsers/${browser}${path}`;
  }
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(query ?? {})) {
    if (v != null && v !== "" && v !== false) q.set(k, String(v));
  }
  if (q.toString()) url += `?${q}`;
  let timer: ReturnType<typeof setTimeout> | undefined;
  if (timeoutMs) {
    const ctrl = new AbortController();
    timer = setTimeout(() => ctrl.abort(), timeoutMs);
    init.signal = ctrl.signal;
  }
  try {
    const r = await fetch(url, { ...init, headers });
    if (r.ok) return r;
    if (r.status === 401) askForToken();
    const text = await r.text().catch(() => "");
    let body: { message?: string; detail?: unknown } = {};
    try {
      body = JSON.parse(text) ?? {};
    } catch {

    }
    if (bareMessage && body.message) throw new ApiError(body.message, r.status);
    const detail = body.detail != null ? String(body.detail) : text;
    throw new ApiError(`${label}: ${r.status}${detail ? ` ${detail}` : ""}`, r.status);
  } catch (e) {
    if (timeoutMs && e instanceof DOMException && e.name === "AbortError") {
      throw new Error(`${label} timed out after ${Math.round(timeoutMs / 1000)}s`);
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
}


async function api<T>(path: string, label: string, o?: Req, empty?: T): Promise<T> {
  const text = await (await send(path, label, o)).text();
  return text ? JSON.parse(text) : (empty as T);
}

const enc = encodeURIComponent;
const fileBody = (file: Blob, name: string) => {
  const body = new FormData();
  body.append("file", file, name);
  return body;
};
/** "all" means no filter for text_side / text_in. */
const unlessAll = (v?: string) => (v === "all" ? undefined : v);

export function startHeartbeat(
  browserId: number,
  leaseId: string,
  ttlSec: number,
  onLost?: () => void,
): () => void {
  const beat = async () => {
    try {
      const r = await fetch(`/v1/leases/${leaseId}/heartbeat`, {
        method: "POST",
        headers: tokenHeaders(),
      });
      if (r.status === 410) {
        LeaseStore.clear(browserId);
        clearInterval(t);
        onLost?.();
      }
    } catch {

    }
  };
  // Check right away so a stale stored lease is dropped before the UI trusts it.
  void beat();
  const t = setInterval(beat, Math.max(Math.floor(ttlSec / 3), 5) * 1000);
  return () => clearInterval(t);
}

// sendBeacon as text/plain is a 422; send an application/json Blob.
export function releaseSync(leaseId: string, browserId?: number): void {
  const body = new Blob([JSON.stringify({ lease_id: leaseId, force: false })], {
    type: "application/json",
  });
  navigator.sendBeacon(withToken("/v1/release"), body);
  if (browserId != null) LeaseStore.clear(browserId);
}

export function subscribeEvents(onEvent: (e: FleetEvent) => void): () => void {
  const es = new EventSource(withToken("/v1/events"));
  es.onmessage = (m) => {
    try {
      onEvent(JSON.parse(m.data));
    } catch {

    }
  };
  return () => es.close();
}

export function snapshotUrl(browserId: number, width = 320): string {
  return withToken(`/v1/browsers/${browserId}/snapshot.jpg?w=${width}&_t=${Date.now()}`);
}


export function recordingScreenshotUrl(
  path: string,
  opts?: { request_id?: string | null; kind?: "viewport" | "full" },
): string {
  const q = new URLSearchParams({ path });
  if (opts?.request_id) q.set("request_id", opts.request_id);
  q.set("kind", opts?.kind || "viewport");
  q.set("_t", String(Date.now()));
  return withToken(`/v1/recordings/screenshot?${q}`);
}


export const listBrowsers = () =>
  api<{ browsers: Browser[]; pool: PoolStats }>("/v1/browsers", "browsers");

export const rentBrowser = (opts: {
  profile?: string | null;
  ttl?: number;
  proxy?: string | null;
}) =>
  api<Browser & { lease_id: string }>("/v1/rent", "rent", {
    method: "POST",
    json: { ...opts, leased_by: "dashboard" },
  });


export const claimBrowser = (browserId: number, ttl = 7200) =>
  api<Browser & { lease_id: string }>(`/v1/browsers/${browserId}/claim`, "claim", {
    method: "POST",
    json: { ttl, leased_by: "dashboard" },
  });

export const releaseBrowser = (opts: {
  lease_id?: string | null;
  browser_id?: number;
  force?: boolean;
  terminate?: boolean;
}) =>
  api<{ status: string; terminated?: boolean }>("/v1/release", "release", { method: "POST", json: opts });


export async function loadBrowserUrl(browserId: number, url: string, timeout = 60): Promise<void> {
  await send("/load", "load", { browser: browserId, method: "POST", query: { url, timeout } });
}

export const saveBrowserGeo = async (
  browserId: number,
  geo: Omit<BrowserGeo, "proxy_geo_stale"> & {
    timezone: string;
    latitude: number;
    longitude: number;
  },
) => (await api<{ geo: BrowserGeo }>("/geo", "geo", { browser: browserId, method: "PUT", json: geo })).geo;


export const detectBrowserGeo = async (browserId: number, timeout = 60) =>
  (await api<{ geo: BrowserGeo }>("/geo/detect", "geo/detect", {
    browser: browserId,
    method: "POST",
    query: { timeout },
  })).geo;


export const setProxy = (browserId: number, proxy: string | null, ttl?: number) =>
  api<Browser & { lease_id?: string; recycled?: boolean }>("/set-proxy", "set-proxy", {
    browser: browserId,
    method: "POST",
    json: { proxy, ttl },
  });

export const exportSession = (browserId: number, opts?: { timeoutMs?: number }) =>
  api<SessionExport>("/session-export", "session-export", {
    browser: browserId,
    timeoutMs: opts?.timeoutMs ?? 20_000,
  });


export const saveSessionBundle = (browserId: number) =>
  api<AutosaveInfo>("/session-bundle/save", "session-bundle/save", { browser: browserId, method: "POST" });


export const listBrowserFiles = (browserId: number) =>
  api<StagedFilesResponse>("/files", "files", { browser: browserId, bareMessage: true }, { files: [] });

export const uploadBrowserFile = (browserId: number, file: File) =>
  api<StagedFilesResponse>(
    "/files",
    "files/upload",
    { browser: browserId, method: "POST", body: fileBody(file, file.name), bareMessage: true },
    { files: [] },
  );

export const deleteBrowserFile = (browserId: number, name: string) =>
  api<StagedFilesResponse>(
    `/files/${enc(name)}`,
    "files/delete",
    { browser: browserId, method: "DELETE", bareMessage: true },
    { files: [] },
  );

export const setInputFiles = (browserId: number, filename: string, selector?: string) =>
  api<{ status: string; filename: string; selector?: string | null; message?: string }>(
    "/set-input-files",
    "set-input-files",
    { browser: browserId, method: "POST", json: { filename, selector: selector || null }, bareMessage: true },
    { status: "set", filename },
  );


export async function startNetworkCapture(browserId: number): Promise<void> {
  await send("/network/start", "network/start", { browser: browserId, method: "POST" });
}

export const stopNetworkCapture = (browserId: number) =>
  api<{ autosaved?: AutosaveInfo | null; autosave_error?: string }>(
    "/network/stop",
    "network/stop",
    { browser: browserId, method: "POST" },
    {},
  );

export async function clearNetworkCapture(browserId: number): Promise<void> {
  await send("/network/clear", "network/clear", { browser: browserId, method: "POST" });
}

export const listNetworkRequests = (
  browserId: number,
  opts: {
    url_contains?: string;
    text_contains?: string;
    text_side?: string;
    text_in?: string;
    method?: string;
    resource_types?: string;
    exclude_resource_types?: string;
    html?: boolean;
    limit?: number;
    timeoutMs?: number;
  } = {},
) => {
  const { timeoutMs, html, text_side, text_in, ...query } = opts;
  return api<NetworkListResponse>("/network", "network", {
    browser: browserId,
    timeoutMs,
    query: { ...query, html: html ? "1" : undefined, text_side: unlessAll(text_side), text_in: unlessAll(text_in) },
  });
};

export const getNetworkRequest = (browserId: number, requestId: string) =>
  api<NetworkRequestDetail>(`/network/${enc(requestId)}`, "network-get", { browser: browserId });

export const exportNetworkRequest = (browserId: number, requestId: string) =>
  api<NetworkExport>(`/network/${enc(requestId)}/export`, "network-export", { browser: browserId });

export async function fetchLiveNetworkScreenshot(
  browserId: number,
  opts?: { request_id?: string | null; kind?: "viewport" | "full" },
): Promise<Blob> {
  const r = await send("/network/screenshot", "network-screenshot", {
    browser: browserId,
    query: { request_id: opts?.request_id, kind: opts?.kind || "viewport" },
  });
  return r.blob();
}


export const listProfiles = async () =>
  (await api<{ profiles?: ProfileInfo[] }>("/v1/profiles", "profiles")).profiles ?? [];

export const patchProfile = (name: string, body: { label: "human" | "agent" }) =>
  api<{ name: string; label: "human" | "agent" }>(
    `/v1/profiles/${enc(name)}`,
    "patch profile",
    { method: "PATCH", json: body },
  );

export async function deleteProfile(name: string): Promise<void> {
  await send(`/v1/profiles/${enc(name)}`, "delete profile", { method: "DELETE" });
}


export const listRecordings = (opts?: { profile?: string; limit?: number; order?: "newest" | "size" }) =>
  api<{ recordings: RecordingSummary[]; count: number; order?: string; usage?: RecordingsUsage }>(
    "/v1/recordings",
    "recordings",
    { query: opts },
  );

export const getRecordingDetail = (path: string) =>
  api<RecordingDetail>("/v1/recordings/detail", "recordings/detail", { query: { path } });

export const exportRecordingSession = (path: string) =>
  api<SessionExport>("/v1/recordings/session-export", "recordings/session-export", { query: { path } });

export const getRecordingNetworkRequest = (path: string, requestId: string) =>
  api<NetworkRequestDetail>("/v1/recordings/network", "recordings/network", {
    query: { path, request_id: requestId },
  });

export const searchRecordingNetwork = (
  path: string,
  textContains: string,
  opts?: { text_side?: string; text_in?: string },
) =>
  api<{ request_ids: string[]; count: number; match_in?: Record<string, string[]> }>(
    "/v1/recordings/network/search",
    "recordings/network/search",
    {
      query: {
        path,
        text_contains: textContains,
        text_side: unlessAll(opts?.text_side),
        text_in: unlessAll(opts?.text_in),
      },
    },
  );

export const exportRecordingNetworkRequest = (path: string, requestId: string) =>
  api<NetworkExport>("/v1/recordings/export", "recordings/export", {
    query: { path, request_id: requestId },
  });

export async function deleteRecording(path: string): Promise<void> {
  await send("/v1/recordings", "recordings delete", { method: "DELETE", query: { path } });
}

export const bulkDeleteRecordings = (paths: string[]) =>
  api<{
    deleted: string[];
    skipped: Array<{ relative: string; reason?: string }>;
    errors: Array<{ relative: string; error: string }>;
    deleted_count: number;
  }>("/v1/recordings/bulk-delete", "recordings/bulk-delete", { method: "POST", json: { paths } });

export const pruneRecordings = (opts: { keep: number; profile?: string }) =>
  api<{ keep: number; removed: number }>("/v1/recordings/prune", "recordings/prune", {
    method: "POST",
    json: opts,
  });


export const getSettings = () => api<SettingsPayload>("/settings", "settings");

export const putSettings = (body: SettingsUpdate) =>
  api<SettingsPayload>("/settings", "settings", { method: "PUT", json: body });
