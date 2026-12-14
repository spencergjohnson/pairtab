import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useParams, Link, useNavigate } from "react-router-dom";
import RFB from "@novnc/novnc";
import { useHeaderSlot } from "../headerSlot";
import { applyRfbViewMode, type VncViewMode } from "../vncViewMode";
import {
  ApiError,
  claimBrowser,
  releaseBrowser,
  LeaseStore,
  startHeartbeat,
  releaseSync,
  exportSession,
  fetchLiveNetworkScreenshot,
  startNetworkCapture,
  stopNetworkCapture,
  saveSessionBundle,
  clearNetworkCapture,
  listNetworkRequests,
  getNetworkRequest,
  exportNetworkRequest,
  loadBrowserUrl,
  saveBrowserGeo,
  detectBrowserGeo,
  isAssistAttention,
  isGoogleCaptcha,
  listBrowserFiles,
  uploadBrowserFile,
  deleteBrowserFile,
  setInputFiles,
  setProxy,
  withToken,
  GEO_CHECK_URL,
  GEO_TEST_URL,
  type Browser,
  type BrowserGeo,
  type SessionExport,
  type StagedFile,
  type NetworkRequestSummary,
  type AutosaveInfo,
} from "../api";
import { browserStatus, terminateBrowser } from "../browser";
import { useFleet } from "../useFleet";
import NetworkRequestInspector, { type NetExportTab } from "./network/NetworkRequestInspector";
import CookieJarPanel from "./network/CookieJarPanel";
import RecordPopover from "./network/RecordPopover";
import ConnectionPathChip from "./ConnectionPathChip";
import InsertPopover from "./InsertPopover";
import Modal from "./Modal";
import Popover from "./Popover";
import { releaseHeldKeys, typeTextIntoVnc } from "../vncType";
import NetworkOverlay, { type NetworkChrome } from "./network/NetworkOverlay";
import { useInspectRequest } from "./network/useInspectRequest";
import { useCapturePreview } from "./network/useCapturePreview";
import { saveBlob } from "./network/downloadCapturedBody";
import { isPageRow } from "./network/pages";
import type { NetworkTypeFilter } from "./network/typeFilters";
import { tabFromHits, type NetworkTextIn, type NetworkTextSide } from "./network/searchFilters";
import { validBrowserSlotId } from "../browserSlot";

const LIVE_RECORD_POLL_MS = 2000;
const LEASE_LOST = "lease expired or stolen — click take over.";
const PASTE_UNAVAILABLE = "paste unavailable — take over or wait for assist mode";

function isLeaseAuthError(e: unknown): boolean {
  if (e instanceof ApiError && (e.status === 401 || e.status === 410)) return true;
  return /lease does not match|lease revoked|Authorization: Bearer/.test(String(e));
}

function isNetworkRequestMissingError(e: unknown): boolean {
  return (e instanceof ApiError && e.status === 404) || String(e).includes("network request not found");
}

const jsonBlob = (data: unknown) =>
  new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });

// noVNC swallows Ctrl+V; type the text as keysyms.
function pasteIntoVnc(rfb: RFB, text: string): void {
  if (!text || rfb.viewOnly) return;
  try {
    rfb.clipboardPasteFrom(text);
  } catch {

  }
  typeTextIntoVnc(rfb, text);
}

const GEO_FIELDS = [
  ["timezone", "America/Chicago", true],
  ["latitude", "32.7767", true],
  ["longitude", "-96.7970", true],
  ["locale", "en-US", false],
  ["city", "Dallas", false],
  ["region", "Texas", false],
  ["country_code", "US", false],
  ["ip", "1.2.3.4", false],
  ["accuracy", "500–2000 m", false],
] as const;

type GeoForm = Record<(typeof GEO_FIELDS)[number][0], string>;

/** Form values from a geo; empty fields keep `prev`. */
function geoToForm(g: BrowserGeo, prev?: GeoForm): GeoForm {
  const out = {} as GeoForm;
  for (const [k] of GEO_FIELDS) {
    const v = g[k];
    out[k] = v != null && v !== "" ? String(v) : prev?.[k] ?? "";
  }
  out.locale ||= "en-US";
  return out;
}

const TYPE_QUERY: Partial<Record<NetworkTypeFilter, { html?: boolean; resource_types?: string }>> = {
  html: { html: true },
  document: { resource_types: "Document" },
  xhr: { resource_types: "XHR,Fetch" },
  script: { resource_types: "Script" },
  image: { resource_types: "Image" },
};

type SearchOverrides = {
  typeFilter?: NetworkTypeFilter;
  textSide?: NetworkTextSide;
  textIn?: NetworkTextIn;
  urlContains?: string;
};

export default function BrowserPage() {
  const { id } = useParams();
  const browserId = Number(id);
  const navigate = useNavigate();
  const [browser, setBrowser] = useState<Browser | null>(null);
  const browserIdRef = useRef<number | null>(null);
  browserIdRef.current = browser?.id ?? null;
  const currentBrowserId = () => {
    const bid = browserIdRef.current;
    if (bid == null) throw new Error("no browser");
    return bid;
  };
  const {
    selectedId,
    netDetail,
    netExport,
    netTab,
    setNetTab,
    copyMessage: netCopyMsg,
    setCopyMessage: setNetCopyMsg,
    select: inspectSelect,
    clear: inspectClear,
    copyTemplate: inspectCopyTemplate,
  } = useInspectRequest({
    loadDetail: (rid) => getNetworkRequest(currentBrowserId(), rid),
    loadExport: (rid) => exportNetworkRequest(currentBrowserId(), rid),
  });
  const [error, setError] = useState<string | null>(null);
  const [connected, setConnected] = useState(false);
  const [reconnectKey, setReconnectKey] = useState(0);
  const vncPendingFailRef = useRef(false);
  const browserStateRef = useRef<string | null>(null);
  browserStateRef.current = browser?.state ?? null;
  const [terminating, setTerminating] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportData, setExportData] = useState<SessionExport | null>(null);
  const [pageRows, setPageRows] = useState<NetworkRequestSummary[]>([]);

  const [networkChrome, setNetworkChrome] = useState<NetworkChrome>("closed");
  const [networkLoading, setNetworkLoading] = useState(false);
  const [networkCapturing, setNetworkCapturing] = useState(false);
  const [networkFilter, setNetworkFilter] = useState("");
  const [networkTextSide, setNetworkTextSide] = useState<NetworkTextSide>("all");
  const [networkTextIn, setNetworkTextIn] = useState<NetworkTextIn>("all");
  const [networkUrlContains, setNetworkUrlContains] = useState("");
  const [networkTypeFilter, setNetworkTypeFilter] = useState<NetworkTypeFilter>("all");
  const [networkRows, setNetworkRows] = useState<NetworkRequestSummary[]>([]);
  const [networkTimeSort, setNetworkTimeSort] = useState<"desc" | "asc">("desc");
  const [lastAutosave, setLastAutosave] = useState<AutosaveInfo | null>(null);
  const [saving, setSaving] = useState(false);
  const [geoSaving, setGeoSaving] = useState(false);
  const [geoDetecting, setGeoDetecting] = useState(false);
  const [geoMsg, setGeoMsg] = useState<string | null>(null);
  const [geoForm, setGeoForm] = useState<GeoForm>(() => geoToForm({}));
  const [geoOpen, setGeoOpen] = useState(false);
  const [leaseId, setLeaseId] = useState<string | null>(() => LeaseStore.get(browserId)?.leaseId ?? null);
  const [claimBusy, setClaimBusy] = useState(false);
  const [pasteModalOpen, setPasteModalOpen] = useState(false);
  const [pasteModalText, setPasteModalText] = useState("");
  const [staged, setStaged] = useState<{ files: StagedFile[]; chooserPending: boolean }>({
    files: [],
    chooserPending: false,
  });
  const [filesBusy, setFilesBusy] = useState(false);
  const [viewMode, setViewMode] = useState<VncViewMode>("fit");
  const viewModeRef = useRef<VncViewMode>(viewMode);
  viewModeRef.current = viewMode;
  const screenRef = useRef<HTMLDivElement | null>(null);
  const rfbRef = useRef<RFB | null>(null);
  const pasteModalTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const requestHostPasteRef = useRef<() => Promise<void>>(async () => {});
  const headerSlot = useHeaderSlot();
  const fleet = useFleet();

  useEffect(() => {
    if (!fleet.loaded) return;
    const b = fleet.browsers.find((x) => x.id === browserId);
    setBrowser(b ?? null);
    if (!b) setError("browser not found (terminated?)");
    if (b?.geo) setGeoForm((prev) => geoToForm(b.geo!, prev));
  }, [fleet, browserId]);

  function dropLease(message?: string) {
    LeaseStore.clear(browserId);
    setLeaseId(null);
    if (message) setError(message);
  }

  function fail(e: unknown) {
    if (isLeaseAuthError(e)) dropLease(LEASE_LOST);
    else setError(String(e));
  }


  async function act(setBusy: ((b: boolean) => void) | null, fn: () => Promise<unknown>, clearError = true) {
    setBusy?.(true);
    if (clearError) setError(null);
    try {
      await fn();
    } catch (e) {
      fail(e);
    } finally {
      setBusy?.(false);
    }
  }

  useEffect(() => {
    if (!leaseId || !browser) return;
    const stop = startHeartbeat(browser.id, leaseId, browser.ttl ?? 600, () =>
      dropLease("lease lost — another client claimed this browser. click take over."),
    );
    const onUnload = () => releaseSync(leaseId, browser.id);
    window.addEventListener("beforeunload", onUnload);
    return () => {
      stop();
      window.removeEventListener("beforeunload", onUnload);
    };
  }, [leaseId, browser?.id, browser?.ttl]);

  const assistMode = isAssistAttention(browser?.attention);
  // Assist mode unlocks input without taking the automation's lease.
  const vncViewOnly = !!browser?.leased && !leaseId && !assistMode;

  useEffect(() => {
    if (!validBrowserSlotId(browserId) || !screenRef.current) return;
    const screen = screenRef.current;
    const wsScheme = window.location.protocol === "https:" ? "wss" : "ws";
    const rfb = new RFB(screen, withToken(`${wsScheme}://${window.location.host}/v1/browsers/${browserId}/vnc/websockify`), {
      credentials: { password: "" },
      shared: true,
    });
    rfb.viewOnly = vncViewOnly;
    rfb.resizeSession = false;
    rfb.background = "#000000";
    applyRfbViewMode(rfb, viewModeRef.current);
    rfbRef.current = rfb;

    const onConnect = () => {
      vncPendingFailRef.current = false;
      setConnected(true);
      applyRfbViewMode(rfb, viewModeRef.current);
    };
    const onDisconnect = (e: { detail: { clean?: boolean } }) => {
      setConnected(false);
      if (e?.detail?.clean) return;
      if (browserStateRef.current == null || browserStateRef.current === "pending") {
        vncPendingFailRef.current = true;
        return;
      }
      setError("VNC disconnected");
    };
    const inScreen = (t: EventTarget | null) => t instanceof Node && screen.contains(t);
    // Capture phase: noVNC preventDefault steals Ctrl/Cmd+V.
    const onKeyDownCapture = (e: KeyboardEvent) => {
      if (rfb.viewOnly || !(e.ctrlKey || e.metaKey) || e.altKey || e.code !== "KeyV" || e.repeat) return;
      if (!inScreen(e.target)) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      void requestHostPasteRef.current();
    };
    const onPaste = (e: ClipboardEvent) => {
      if (rfb.viewOnly || !inScreen(e.target)) return;
      const text = e.clipboardData?.getData("text/plain");
      e.preventDefault();
      e.stopPropagation();
      if (text) pasteIntoVnc(rfb, text);
      else void requestHostPasteRef.current();
    };
    rfb.addEventListener("connect", onConnect);
    rfb.addEventListener("disconnect", onDisconnect);
    screen.addEventListener("keydown", onKeyDownCapture, true);
    screen.addEventListener("paste", onPaste);

    return () => {
      rfbRef.current = null;
      screen.removeEventListener("keydown", onKeyDownCapture, true);
      screen.removeEventListener("paste", onPaste);
      try {
        rfb.removeEventListener("connect", onConnect);
        rfb.removeEventListener("disconnect", onDisconnect);
        rfb.disconnect();
      } catch {

      }
    };
    // viewMode and viewOnly are applied live below so toggling them does not reconnect.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [browserId, leaseId, reconnectKey]);

  // The first WS can die while the slot is still pending; retry once it is up.
  useEffect(() => {
    if (!vncPendingFailRef.current) return;
    if (browser?.state !== "ready" && browser?.state !== "leased") return;
    vncPendingFailRef.current = false;
    setReconnectKey((k) => k + 1);
  }, [browser?.state]);

  useEffect(() => {
    if (rfbRef.current) rfbRef.current.viewOnly = vncViewOnly;
  }, [vncViewOnly]);

  useEffect(() => {
    if (rfbRef.current) applyRfbViewMode(rfbRef.current, viewMode);
  }, [viewMode]);

  useEffect(() => {
    if (!pasteModalOpen) return;
    const t = window.setTimeout(() => pasteModalTextareaRef.current?.focus(), 0);
    return () => window.clearTimeout(t);
  }, [pasteModalOpen]);

  useEffect(() => {
    void refreshStagedFiles();
  }, [leaseId, browser?.id]);

  useEffect(() => {
    if (!leaseId || !browser || staged.files.length === 0) return;
    const t = window.setInterval(() => void refreshStagedFiles(), 2000);
    return () => window.clearInterval(t);
  }, [leaseId, browser?.id, staged.files.length]);

  function takeOver() {
    if (!browser || claimBusy) return;
    void act(setClaimBusy, async () => {
      const { lease_id, ...rest } = await claimBrowser(browser.id, 7200);
      LeaseStore.set(rest.id, lease_id, rest.expires_at ?? 0);
      setBrowser(rest);
      setLeaseId(lease_id);
      setReconnectKey((k) => k + 1);
    });
  }

  function openPasteModal(rfb: RFB) {
    releaseHeldKeys(rfb);
    setPasteModalText("");
    setPasteModalOpen(true);
  }

  function closePasteModal() {
    setPasteModalOpen(false);
    setPasteModalText("");
  }

  async function requestHostPaste() {
    const rfb = rfbRef.current;
    if (!rfb || rfb.viewOnly) {
      setError(PASTE_UNAVAILABLE);
      return;
    }
    setError(null);
    try {
      const text = await navigator.clipboard.readText();
      if (!text) return openPasteModal(rfb);
      rfb.focus();
      pasteIntoVnc(rfb, text);
    } catch {
      openPasteModal(rfb);
    }
  }
  requestHostPasteRef.current = requestHostPaste;

  function submitPasteModal() {
    const rfb = rfbRef.current;
    if (!rfb || rfb.viewOnly) {
      setError(PASTE_UNAVAILABLE);
      return;
    }
    if (!pasteModalText) return;
    closePasteModal();
    setError(null);
    rfb.focus();
    pasteIntoVnc(rfb, pasteModalText);
  }

  const applyStaged = (d: { files?: StagedFile[]; chooser_pending?: boolean }) =>
    setStaged({ files: d.files || [], chooserPending: !!d.chooser_pending });

  async function refreshStagedFiles() {
    if (!browser || !leaseId) return applyStaged({});
    try {
      applyStaged(await listBrowserFiles(browser.id));
    } catch {

    }
  }

  async function onSelectRemoteFile(files: File[]) {
    if (!files.length) return;
    if (!browser || !leaseId) {
      setError("file upload unavailable — take over first");
      return;
    }
    await act(setFilesBusy, async () => {
      const failures: string[] = [];
      let lastUploaded: string | null = null;
      for (const file of files) {
        try {
          const d = await uploadBrowserFile(browser.id, file);
          applyStaged(d);
          lastUploaded = d.uploaded?.name || file.name;
        } catch (e) {
          failures.push(`${file.name}: ${e}`);
        }
      }
      if (files.length === 1 && lastUploaded) {
        try {
          const attached = await setInputFiles(browser.id, lastUploaded);
          if (attached.status === "awaiting_chooser") {
            setError(attached.message || "File is staged. Click the site's upload control to attach it.");
          }
        } catch (e) {
          setError(String(e));
        }
      }
      await refreshStagedFiles();
      if (failures.length) setError(`${failures.length} of ${files.length} failed: ${failures.join("; ")}`);
    });
  }

  function onAttachStagedFile(name: string) {
    if (!browser || !leaseId) return;
    void act(setFilesBusy, async () => {
      await setInputFiles(browser.id, name);
      await refreshStagedFiles();
    });
  }

  function onDeleteStagedFile(name: string) {
    if (!browser || !leaseId) return;
    void act(setFilesBusy, async () => applyStaged(await deleteBrowserFile(browser.id, name)));
  }

  function release() {
    if (!browser || !leaseId) return;
    void act(null, async () => {
      await releaseBrowser({ lease_id: leaseId, force: false });
      LeaseStore.clear(browser.id);
      setLeaseId(null);
    }, false);
  }

  async function terminate() {
    if (!browser) return;
    setTerminating(true);
    try {
      if (await terminateBrowser(browser)) navigate("/");
      else setTerminating(false);
    } catch (e) {
      setError(String(e));
      setTerminating(false);
    }
  }

  function openPage(url: string) {
    if (browser && leaseId) void act(null, () => loadBrowserUrl(browser.id, url, 60));
  }

  function autoFillGeo() {
    if (!browser || !leaseId) return;
    setGeoMsg(null);
    void act(setGeoDetecting, async () => {
      const geo = await detectBrowserGeo(browser.id, 60);
      setGeoForm(geoToForm(geo));
      setGeoMsg(
        `filled · ${geo.city || "—"} ${geo.timezone}` +
          (geo.accuracy != null ? ` · ±${geo.accuracy} m` : "") +
          " — review & save",
      );
    });
  }

  function saveGeo(e: React.FormEvent) {
    e.preventDefault();
    if (!browser || !leaseId) return;
    if (!browser.profile) {
      setError("geo can only be saved on a named profile");
      return;
    }
    setGeoMsg(null);
    void act(setGeoSaving, async () => {
      const f = Object.fromEntries(Object.entries(geoForm).map(([k, v]) => [k, v.trim()])) as GeoForm;
      const lat = Number(f.latitude);
      const lng = Number(f.longitude);
      if (!f.timezone) throw new Error("timezone is required");
      if (!Number.isFinite(lat) || !Number.isFinite(lng)) {
        throw new Error("latitude and longitude must be numbers");
      }
      const accuracy = f.accuracy ? Number(f.accuracy) : undefined;
      if (accuracy != null && !(Number.isFinite(accuracy) && accuracy > 0)) {
        throw new Error("accuracy must be a positive number of meters");
      }
      const geo = await saveBrowserGeo(browser.id, {
        timezone: f.timezone,
        latitude: lat,
        longitude: lng,
        locale: f.locale || "en-US",
        city: f.city,
        region: f.region,
        country_code: f.country_code,
        ip: f.ip,
        ...(accuracy != null ? { accuracy } : {}),
      });
      setBrowser((b) => (b ? { ...b, geo } : b));
      if (geo.accuracy != null) setGeoForm((g) => ({ ...g, accuracy: String(geo.accuracy) }));
      setGeoMsg(
        `saved · spoofing ${geo.timezone} @ ${geo.latitude}, ${geo.longitude}` +
          (geo.accuracy != null ? ` ±${geo.accuracy} m` : ""),
      );
    });
  }

  async function applyProxy() {
    if (!browser) return;
    const next = window.prompt("Set proxy (recycles container). Empty clears proxy.", browser.proxy || "");
    if (next === null) return;
    try {
      const prevId = browser.id;
      const res = await setProxy(prevId, next.trim() || null);
      if (res.lease_id) {
        LeaseStore.clear(prevId);
        LeaseStore.set(res.id, res.lease_id, res.expires_at ?? 0);
        setLeaseId(res.lease_id);
      }
      setBrowser(res);
      setError(null);
      if (res.id !== prevId) navigate(`/browser/${res.id}`);
      else setReconnectKey((k) => k + 1);
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    }
  }

  async function openNetwork() {
    if (!browser || !leaseId) return;
    setNetworkChrome("max");
    setError(null);
    await refreshNetwork();
  }

  function toggleNetwork() {
    if (networkChrome === "max") setNetworkChrome("closed");
    else void openNetwork();
  }

  function searchQuery(o: SearchOverrides = {}) {
    return {
      text_contains: networkFilter.trim() || undefined,
      text_side: o.textSide ?? networkTextSide,
      text_in: o.textIn ?? networkTextIn,
      url_contains: (o.urlContains ?? networkUrlContains).trim() || undefined,
      limit: 100,
      ...(TYPE_QUERY[o.typeFilter ?? networkTypeFilter] ?? { exclude_resource_types: "Image" }),
    };
  }

  const liveId = () => {
    const bid = browser?.id ?? browserId;
    return leaseId && validBrowserSlotId(bid) ? bid : null;
  };

  async function refreshNetwork(o?: SearchOverrides): Promise<void> {
    const bid = liveId();
    if (bid == null) return;
    setNetworkLoading(true);
    setNetCopyMsg(null);
    try {
      const query = searchQuery(o);
      const [data, htmlData] = await Promise.all([
        listNetworkRequests(bid, query),
        listNetworkRequests(bid, { html: true, limit: 100 }),
      ]);
      setNetworkRows(data.requests);
      setPageRows(htmlData.requests.filter(isPageRow));
      setNetworkCapturing(Boolean(data.capturing));
      setExporting(true);
      try {
        setExportData(await exportSession(bid));
      } catch {
        /* cookie jar is best effort on refresh */
      } finally {
        setExporting(false);
      }
      if (selectedId && !data.requests.some((r) => r.request_id === selectedId)) inspectClear();
    } catch (e) {
      fail(e);
    } finally {
      setNetworkLoading(false);
    }
  }

  async function pollLiveNetwork() {
    const bid = liveId();
    if (bid == null) return;
    try {
      const data = await listNetworkRequests(bid, searchQuery());
      setNetworkRows(data.requests);
      setNetworkCapturing(Boolean(data.capturing));
    } catch {
      // Watch only: don't drop the lease or flash the table.
    }
  }

  const networkMatchInById = useMemo(
    () => Object.fromEntries(networkRows.filter((r) => r.match_in?.length).map((r) => [r.request_id, r.match_in!])),
    [networkRows],
  );

  function recordNetwork() {
    const bid = liveId();
    if (bid == null) return;
    setNetworkLoading(true);
    setError(null);
    startNetworkCapture(bid).then(
      () => {
        setNetworkCapturing(true);
        return refreshNetwork();
      },
      (e) => {
        fail(e);
        setNetworkLoading(false);
      },
    );
  }

  useEffect(() => {
    if (!networkCapturing || !leaseId || !validBrowserSlotId(browserId)) return;
    let cancelled = false;
    const tick = () => {
      if (!cancelled) void pollLiveNetwork();
    };
    tick();
    const handle = window.setInterval(tick, LIVE_RECORD_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(handle);
    };
  }, [networkCapturing, leaseId, browserId, browser?.id, networkFilter, networkTypeFilter, networkTextSide, networkTextIn, networkUrlContains]);

  function stopNetwork() {
    const bid = liveId();
    if (bid == null) return;
    void act(setNetworkLoading, async () => {
      const res = await stopNetworkCapture(bid);
      setNetworkCapturing(false);
      if (res.autosave_error) setError(`Stopped; save failed: ${res.autosave_error}`);
      else if (res.autosaved) setLastAutosave(res.autosaved);
      await refreshNetwork();
    });
  }

  function clearNetwork() {
    if (!browser || !leaseId) return;
    void act(setNetworkLoading, async () => {
      await clearNetworkCapture(browser.id);
      inspectClear();
      setNetworkRows([]);
      await refreshNetwork();
    });
  }

  function loadSessionJar() {
    if (browser && leaseId) void act(setExporting, async () => setExportData(await exportSession(browser.id)), false);
  }

  function saveRecording() {
    if (browser && leaseId) void act(setSaving, async () => setLastAutosave(await saveSessionBundle(browser.id)));
  }

  async function loadNetworkRequestDetail(requestId: string, tab?: NetExportTab) {
    if (!browser) return;
    setNetworkLoading(true);
    try {
      await inspectSelect(requestId, tab ? { tab } : undefined);
    } catch (e) {
      if (!isLeaseAuthError(e) && isNetworkRequestMissingError(e)) {
        setNetworkRows((rows) => rows.filter((r) => r.request_id !== requestId));
        inspectClear();
        setNetCopyMsg("Request no longer in buffer (cleared or evicted)");
      } else {
        fail(e);
      }
    } finally {
      setNetworkLoading(false);
    }
  }

  const isTerminating = browser?.state === "terminating";
  const weHoldLease = !!leaseId && !!browser?.leased && !isTerminating;
  const otherHoldsLease = !!browser?.leased && !leaseId && !isTerminating;
  // Idle or someone else's lease both need a claim; pending/terminating can't be claimed.
  const canTakeOver = !!browser && !weHoldLease && !isTerminating && browser.state !== "pending";
  const showPaste = weHoldLease || assistMode;
  const googleCaptcha = isGoogleCaptcha(browser?.attention);

  // Page rows come from their own html=1 fetch so filters never hide them.
  const captureRows = useMemo(
    () => [...new Map([...networkRows, ...pageRows].map((r) => [r.request_id, r])).values()],
    [pageRows, networkRows],
  );
  const inspectRows = useMemo(() => {
    const rows = [...(["all", "html", "document"].includes(networkTypeFilter) ? captureRows : networkRows)];
    const dir = networkTimeSort === "desc" ? -1 : 1;
    const key = (w?: number | null) => (w != null && Number.isFinite(w) ? w : null);
    return rows.sort((a, b) => {
      const aw = key(a.wall_time);
      const bw = key(b.wall_time);
      if (aw == null || bw == null) return aw == null ? (bw == null ? 0 : 1) : -1;
      return aw === bw ? 0 : aw < bw ? -dir : dir;
    });
  }, [captureRows, networkRows, networkTimeSort, networkTypeFilter]);
  const fetchLiveShot = useCallback(
    (kind: "viewport" | "full", requestId: string | null) =>
      fetchLiveNetworkScreenshot(currentBrowserId(), { request_id: requestId, kind }),
    [],
  );
  const capture = useCapturePreview({
    rows: captureRows,
    selectedId,
    selectedDetail: netDetail,
    emptyBodyMessage: "No response body stored.",
    shots: { fetchBlob: fetchLiveShot },
  });

  function setRfbViewMode(mode: VncViewMode) {
    viewModeRef.current = mode;
    setViewMode(mode);
    if (rfbRef.current) applyRfbViewMode(rfbRef.current, mode);
  }

  const takeOverLink = (
    <button type="button" onClick={takeOver} disabled={claimBusy} className="underline font-bold">
      {claimBusy ? "taking over…" : "take over"}
    </button>
  );

  const sessionChrome = (
    <div className="flex items-center gap-2 flex-nowrap">
      <Link to="/" className="text-slate-400 hover:text-slate-100 text-sm shrink-0" title="all browsers">
        ←
      </Link>
      <h1 className="text-sm font-semibold min-w-0 truncate">
        #{browserId}
        {browser?.profile ? <span className="text-accent">@{browser.profile}</span> : null}
      </h1>
      <span className="header-chip">{browser ? browserStatus(browser, weHoldLease)[1] : "loading…"}</span>
      <span
        className={`header-vnc${connected ? "" : " is-down"}`}
        title={connected ? "vnc connected" : "vnc disconnected"}
      >
        <span className="header-vnc-dot" aria-hidden />
        VNC
      </span>

      {weHoldLease && (
        <div className="toolbar-seg">
          <button
            type="button"
            onClick={toggleNetwork}
            aria-pressed={networkChrome !== "closed"}
            className={`toolbar-seg-item${networkChrome !== "closed" ? " btn-toolbar-active" : ""}`}
          >
            Network
          </button>
          <button
            type="button"
            onClick={() => setGeoOpen(!geoOpen)}
            aria-pressed={geoOpen}
            className={`toolbar-seg-item${geoOpen ? " btn-toolbar-active" : ""}`}
            title="Egress IP, proxy and geo spoof"
          >
            Geo / proxy
          </button>
          <Popover
            label="session"
            title="Session cookies, copy, and push"
            disabled={!leaseId}
            className="toolbar-seg-item"
            onOpen={loadSessionJar}
            panelClassName="w-[min(36rem,calc(100vw-2rem))] max-h-[60vh] overflow-auto"
          >
            <CookieJarPanel cookies={exportData?.cookies} loading={exporting} emptyMessage="no jar yet" defaultOpen />
          </Popover>
        </div>
      )}
      {weHoldLease && (
        <RecordPopover
          networkCapturing={networkCapturing}
          requestCount={networkCapturing ? networkRows.length : undefined}
          busy={networkLoading}
          disabled={!connected}
          onRecord={recordNetwork}
          onStop={stopNetwork}
          connectionPath={browser?.connection_path}
        />
      )}
      <div className="hidden xl:block max-w-[22rem]">
        <ConnectionPathChip path={browser?.connection_path} />
      </div>
      {showPaste && (
        <InsertPopover
          disabled={!connected}
          connected={connected}
          files={staged.files}
          chooserPending={staged.chooserPending}
          busy={filesBusy}
          onOpen={() => void refreshStagedFiles()}
          onPaste={() => void requestHostPaste()}
          onSelectFile={(files) => void onSelectRemoteFile(files)}
          onAttach={onAttachStagedFile}
          onDelete={onDeleteStagedFile}
        />
      )}
      {canTakeOver && (
        <button
          type="button"
          onClick={takeOver}
          disabled={claimBusy}
          className="btn-toolbar btn-toolbar-warn"
          title={
            otherHoldsLease
              ? "Steal the lease in place (same proxy and tabs)"
              : "Claim this idle browser (same proxy and tabs)"
          }
        >
          {claimBusy ? "Taking over…" : "Take over"}
        </button>
      )}
      {browser && (
        <div className="inline-flex items-center gap-2">
          {weHoldLease && (
            <button type="button" onClick={release} className="btn-toolbar btn-toolbar-danger">
              Release
            </button>
          )}
          <button
            type="button"
            onClick={terminate}
            disabled={terminating || isTerminating}
            title={isTerminating ? "Stop already in progress" : "Stop and remove the container"}
            className="btn-toolbar btn-toolbar-terminate"
          >
            {terminating || isTerminating ? "Terminating…" : "Terminate"}
          </button>
        </div>
      )}
    </div>
  );

  const networkPanel = (
    <div className="surface p-3 text-sm h-full min-h-0 flex flex-col">
      <NetworkRequestInspector
        rows={inspectRows}
        selectedId={selectedId}
        layout="preview"
        onSelectRow={(row) => void loadNetworkRequestDetail(row.request_id, tabFromHits(row.match_in))}
        textFilter={networkFilter}
        onTextFilterChange={setNetworkFilter}
        onTextFilterSubmit={() => void refreshNetwork()}
        textSide={networkTextSide}
        onTextSideChange={(v) => {
          setNetworkTextSide(v);
          void refreshNetwork({ textSide: v });
        }}
        textIn={networkTextIn}
        onTextInChange={(v) => {
          setNetworkTextIn(v);
          void refreshNetwork({ textIn: v });
        }}
        urlContains={networkUrlContains}
        onUrlContainsChange={setNetworkUrlContains}
        onUrlContainsSubmit={() => void refreshNetwork()}
        matchInById={networkMatchInById}
        onClearSearchFilters={() => {
          setNetworkTextSide("all");
          setNetworkTextIn("all");
          setNetworkUrlContains("");
          setNetworkTypeFilter("all");
          void refreshNetwork({ textSide: "all", textIn: "all", urlContains: "", typeFilter: "all" });
        }}
        typeFilter={networkTypeFilter}
        onTypeFilterChange={(key) => {
          setNetworkTypeFilter(key);
          void refreshNetwork({ typeFilter: key });
        }}
        typeFiltersDisabled={networkLoading}
        emptyMessage={
          networkFilter.trim() || networkUrlContains.trim() || networkTypeFilter !== "all"
            ? "no matches"
            : "no requests yet — start from Record, then refresh"
        }
        timeSort={networkTimeSort}
        onToggleTimeSort={() => setNetworkTimeSort((s) => (s === "desc" ? "asc" : "desc"))}
        capture={capture}
        netDetail={netDetail}
        netExport={netExport}
        netTab={netTab}
        onNetTabChange={setNetTab}
        sessionCookies={exportData?.cookies}
        onCopyExport={() => void inspectCopyTemplate()}
        copyMessage={netCopyMsg}
        snippetClassName="input-chrome p-3 overflow-auto max-h-64 text-xs text-slate-300 whitespace-pre-wrap"
        toolbarEnd={
          <>
            <button
              type="button"
              onClick={saveRecording}
              disabled={!leaseId || saving}
              className="btn-ghost"
              title="Save the capture so far under Recordings"
            >
              {saving ? "saving…" : "Save recording"}
            </button>
            <button type="button" onClick={() => void refreshNetwork()} disabled={networkLoading} className="btn-ghost">
              {networkLoading ? "loading…" : "refresh"}
            </button>
          </>
        }
        aboveTable={
          <div className="flex flex-wrap gap-2 items-center mb-3">
            <button
              type="button"
              onClick={clearNetwork}
              disabled={networkLoading}
              className="btn-ghost btn-sm"
              title="Clear the capture buffer"
            >
              clear
            </button>
          </div>
        }
        exportActions={
          <button
            type="button"
            onClick={() => netExport && saveBlob(jsonBlob(netExport.template), `request-template-${netExport.request_id}.json`)}
            disabled={!netExport}
            className="btn-ghost"
          >
            download
          </button>
        }
      />
    </div>
  );

  return (
    <div className="h-full flex flex-col min-h-0 px-6 py-3 overflow-hidden">
      {headerSlot ? createPortal(sessionChrome, headerSlot) : null}

      <div className="shrink-0">
        {assistMode && (
          <div className="banner-bad mb-3">
            <strong>{googleCaptcha ? "GOOGLE CAPTCHA" : "CAPTCHA"}</strong> — solve in the viewer below. Automation is
            waiting
            {canTakeOver ? (
              <>
                . {takeOverLink} to claim the lease in place (the test keeps waiting)
              </>
            ) : null}
            {browser?.attention?.message ? ` — ${browser.attention.message}` : "."}
          </div>
        )}
        {otherHoldsLease && !assistMode && (
          <div className="banner-warn mb-3">
            read-only — this browser is being driven by <strong>{browser?.leased_by}</strong>.{" "}
            {canTakeOver ? takeOverLink : <>click "take over"</>} to claim the lease in place (same proxy and tabs)
            and interact.
            {browser?.profile ? " take over is also required before you can use geo/ip." : ""}
          </div>
        )}
        {isTerminating && (
          <div className="banner-info mb-3">
            terminating — container is stopping. take over is unavailable until it is gone; launch the profile again
            after it disappears.
          </div>
        )}
        {canTakeOver && !otherHoldsLease && !assistMode && (
          <div className="banner-info mb-3">
            {browser?.profile ? "idle named profile — " : "idle — "}
            click <strong>take over</strong> to reclaim the lease (same proxy and tabs) and unlock{" "}
            <strong>geo/ip</strong> / capture tools, or <strong>terminate</strong> to stop and remove the container.
          </div>
        )}
        {error && <div className="banner-bad mb-3">{error}</div>}
      </div>

      {weHoldLease && geoOpen && (
        <div className="mb-3 shrink-0 max-h-[42vh] overflow-y-auto">
          <div className="surface p-4 text-sm">
            <div className="mb-3">
              <div className="text-slate-100 mb-1">geo / ip / proxy</div>
              <div className="text-xs text-slate-500">
                check egress IP, set proxy, then save geo spoof on a named profile.
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2 mb-3">
              <button type="button" onClick={() => openPage(GEO_CHECK_URL)} className="btn-ghost" title={`Open ${GEO_CHECK_URL}`}>
                check IP
              </button>
              <button type="button" onClick={() => openPage(GEO_TEST_URL)} className="btn-ghost" title={`Open ${GEO_TEST_URL}`}>
                test-geo
              </button>
              <button
                type="button"
                onClick={() => void applyProxy()}
                className="btn-ghost"
                title="Recycles the container onto a new proxy"
              >
                set proxy
              </button>
              <span className="text-xs text-slate-400">proxy: {browser?.proxy || "none"}</span>
            </div>
            {browser?.profile ? (
              <form onSubmit={saveGeo}>
                <div className="text-slate-100 mb-1">profile geo spoof</div>
                <div className="text-xs text-slate-500 mb-3">
                  auto-fill opens browserleaks.com/ip in this browser (via proxy), parses the page, and fills the
                  fields below. review / edit, then save & apply to write geo.json and spoof CDP. leave accuracy blank
                  to sample 500–2000 m on save.
                </div>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-2 mb-3">
                  {GEO_FIELDS.map(([key, placeholder, required]) => (
                    <label key={key} className="flex flex-col gap-1 text-xs text-slate-400">
                      {key}
                      {required ? " *" : ""}
                      <input
                        value={geoForm[key]}
                        onChange={(e) => setGeoForm((f) => ({ ...f, [key]: e.target.value }))}
                        placeholder={placeholder}
                        required={required}
                        disabled={geoDetecting}
                        className="input-chrome px-2 py-1 text-sm text-slate-100"
                      />
                    </label>
                  ))}
                </div>
                <div className="flex items-center gap-2 flex-wrap">
                  <button type="button" onClick={autoFillGeo} disabled={geoDetecting || geoSaving} className="btn-chrome">
                    {geoDetecting ? "auto-filling…" : "auto-fill"}
                  </button>
                  <button type="submit" disabled={geoSaving || geoDetecting} className="btn-ok">
                    {geoSaving ? "saving…" : "save & apply"}
                  </button>
                  {browser.geo?.timezone && (
                    <span className="text-xs text-slate-400">
                      current: {browser.geo.city || "—"} {browser.geo.timezone}
                      {browser.geo.proxy_geo_stale ? " (stale vs proxy)" : ""}
                    </span>
                  )}
                  {geoMsg && <span className="text-xs text-ok">{geoMsg}</span>}
                </div>
              </form>
            ) : (
              <div className="text-xs text-slate-500 border border-border rounded px-3 py-2">
                geo spoof save requires a named profile — check IP / set proxy still work here.
              </div>
            )}
          </div>
        </div>
      )}

      {pasteModalOpen && (
        <Modal label="Paste into remote browser" onClose={closePasteModal} className="w-full max-w-lg p-4 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-sm text-slate-100">Paste into remote</h2>
            <button type="button" className="text-xs text-slate-400 hover:text-slate-100" onClick={closePasteModal}>
              close
            </button>
          </div>
          <p className="text-xs text-slate-500">
            Clipboard access blocked or empty — paste or type text here, then Insert.
          </p>
          <textarea
            ref={pasteModalTextareaRef}
            value={pasteModalText}
            onChange={(e) => setPasteModalText(e.target.value)}
            rows={6}
            className="input-chrome w-full p-2 text-sm text-slate-100 font-mono"
            placeholder="Paste text here…"
          />
          <div className="flex justify-end gap-2">
            <button type="button" className="btn-ghost" onClick={closePasteModal}>
              cancel
            </button>
            <button type="button" className="btn-chrome" disabled={!pasteModalText} onClick={submitPasteModal}>
              Insert
            </button>
          </div>
        </Modal>
      )}

      <div className="relative w-full flex-1 min-h-0">
        <div
          ref={screenRef}
          className="vnc-screen bg-black border border-border rounded-lg overflow-hidden w-full h-full"
        />
        <NetworkOverlay
          chrome={networkChrome}
          title="Network"
          subtitle={networkCapturing ? (networkLoading ? "copying bodies…" : "recording") : null}
          requestCount={inspectRows.length}
          onMinimize={() => setNetworkChrome("min")}
          onMaximize={() => void openNetwork()}
          onClose={() => setNetworkChrome("closed")}
        >
          {networkPanel}
        </NetworkOverlay>
        <div className="pointer-events-none absolute top-2 left-2 z-10 flex flex-col items-start gap-1">
          <div className="pointer-events-auto inline-flex rounded border border-border overflow-hidden text-xs">
            {(
              [
                ["fit", "Fit", "Scale remote desktop to fit the viewer"],
                ["pan", "1:1", "1:1 pixels — drag to pan (better for precise taps)"],
              ] as const
            ).map(([mode, label, title], i) => (
              <button
                key={mode}
                type="button"
                className={`px-2 py-1 ${i ? "border-l border-border " : ""}${
                  viewMode === mode ? "bg-accent text-bg" : "bg-panel text-slate-300 hover:bg-bg"
                }`}
                aria-pressed={viewMode === mode}
                onClick={() => setRfbViewMode(mode)}
                title={title}
              >
                {label}
              </button>
            ))}
          </div>
          {viewMode === "pan" ? (
            <div className="text-[11px] text-slate-300 bg-black/70 px-2 py-1 rounded">
              drag to pan · tap = click · long-press = right-click
            </div>
          ) : null}
        </div>
        {lastAutosave ? (
          <Link
            to={`/recordings?path=${encodeURIComponent(lastAutosave.relative || lastAutosave.path)}`}
            className="absolute bottom-2 left-2 z-10 text-xs text-ok/90 truncate max-w-xs hover:underline font-mono bg-black/70 px-2 py-1 rounded"
            title={lastAutosave.path}
          >
            saved {lastAutosave.relative || lastAutosave.path}
          </Link>
        ) : null}
      </div>
    </div>
  );
}
