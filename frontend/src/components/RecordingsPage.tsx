import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import {
  bulkDeleteRecordings,
  deleteRecording,
  exportRecordingNetworkRequest,
  exportRecordingSession,
  getRecordingDetail,
  getRecordingNetworkRequest,
  listRecordings,
  pruneRecordings,
  recordingScreenshotUrl,
  searchRecordingNetwork,
  type NetworkRequestSummary,
  type RecordingDetail,
  type RecordingsUsage,
  type RecordingSummary,
  type SessionExport,
} from "../api";
import { fmtBytes, fmtWhen } from "../format";
import NetworkRequestInspector from "./network/NetworkRequestInspector";
import RecordingPagesView from "./network/RecordingPagesView";
import RecordingTimeline from "./network/RecordingTimeline";
import CookieJarPanel from "./network/CookieJarPanel";
import { useInspectRequest } from "./network/useInspectRequest";
import { useCapturePreview } from "./network/useCapturePreview";
import { groupRequestsByPage } from "./network/pages";
import { rowMatchesTypeFilter, type NetworkTypeFilter } from "./network/typeFilters";
import { tabFromHits, type NetworkTextIn, type NetworkTextSide } from "./network/searchFilters";

const LIST_INITIAL = 10;
const LIST_STEP = 10;
const LIST_MAX = 200;
const EMPTY_BODY = "No response body stored in this recording.";

export default function RecordingsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const openPath = searchParams.get("path") || "";

  const [rows, setRows] = useState<RecordingSummary[]>([]);
  const [usage, setUsage] = useState<RecordingsUsage | null>(null);
  const profileFilter = searchParams.get("profile") || "";
  const [order, setOrder] = useState<"size" | "newest">("newest");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [keepN, setKeepN] = useState("20");
  const [listLimit, setListLimit] = useState(LIST_INITIAL);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [detail, setDetail] = useState<RecordingDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const recPathRef = useRef(openPath);
  recPathRef.current = detail?.relative || openPath;
  const inspect = useInspectRequest({
    loadDetail: (id) => getRecordingNetworkRequest(recPathRef.current, id),
    loadExport: (id) => exportRecordingNetworkRequest(recPathRef.current, id),
  });
  const [textFilter, setTextFilter] = useState("");
  const [textSide, setTextSide] = useState<NetworkTextSide>("all");
  const [textIn, setTextIn] = useState<NetworkTextIn>("all");
  const [urlContains, setUrlContains] = useState("");
  const [matchInById, setMatchInById] = useState<Record<string, string[]>>({});
  /** null = show all; Set = server body/header search hits (Enter to apply). */
  const [matchedIds, setMatchedIds] = useState<Set<string> | null>(null);
  const [searchLoading, setSearchLoading] = useState(false);
  const searchTokenRef = useRef(0);
  const [typeFilter, setTypeFilter] = useState<NetworkTypeFilter>("all");
  const [timeSort, setTimeSort] = useState<"desc" | "asc">("desc");
  const [sessionExport, setSessionExport] = useState<SessionExport | null>(null);
  const [pageIndex, setPageIndex] = useState(0);
  const fail = (e: unknown) => setError(e instanceof Error ? e.message : String(e));

  function setParams(edit: (p: URLSearchParams) => void) {
    const next = new URLSearchParams(searchParams);
    edit(next);
    setSearchParams(next);
  }

  function resetSearch() {
    searchTokenRef.current += 1;
    setMatchedIds(null);
    setMatchInById({});
  }

  const refreshList = useCallback(
    async (limit: number, more = false) => {
      (more ? setLoadingMore : setLoading)(true);
      setError(null);
      try {
        const res = await listRecordings({ profile: profileFilter.trim() || undefined, order, limit });
        setRows(res.recordings || []);
        setUsage(res.usage || null);
        if (!more) setSelected(new Set());
      } catch (e) {
        fail(e);
      } finally {
        setLoading(false);
        setLoadingMore(false);
      }
    },
    [profileFilter, order],
  );

  useEffect(() => {
    setListLimit(LIST_INITIAL);
    void refreshList(LIST_INITIAL);
  }, [refreshList]);

  function showMore() {
    const next = Math.min(listLimit + LIST_STEP, LIST_MAX);
    if (next <= listLimit) return;
    setListLimit(next);
    void refreshList(next, true);
  }

  const hasMore = rows.length >= listLimit && listLimit < LIST_MAX;
  const ofTotal = usage && usage.count > rows.length ? ` of ${usage.count}` : "";

  const loadDetail = useCallback(async (path: string) => {
    if (!path) {
      setDetail(null);
      return;
    }
    setDetailLoading(true);
    setError(null);
    inspect.clear();
    setSessionExport(null);
    resetSearch();
    try {
      setDetail(await getRecordingDetail(path));
      setSessionExport(await exportRecordingSession(path).catch(() => null));
    } catch (e) {
      setDetail(null);
      fail(e);
    } finally {
      setDetailLoading(false);
    }
  }, [inspect.clear]);

  useEffect(() => {
    if (openPath) void loadDetail(openPath);
    else setDetail(null);
  }, [openPath, loadDetail]);

  const openRecording = (relative: string) => setParams((p) => p.set("path", relative));

  function closeDetail() {
    setParams((p) => {
      p.delete("path");
      p.delete("view");
    });
    setDetail(null);
    inspect.clear();
    setSessionExport(null);
    resetSearch();
  }

  const hasNetwork = (detail?.request_count || 0) > 0;

  async function selectRequest(row: NetworkRequestSummary) {
    if (!detail?.relative) return;
    if (row.request_id === inspect.selectedId && inspect.netDetail) return;
    try {
      await inspect.select(row.request_id, { tab: tabFromHits(matchInById[row.request_id]) });
    } catch (e) {
      fail(e);
    }
  }

  async function runNetworkSearch(opts?: { textSide?: NetworkTextSide; textIn?: NetworkTextIn }) {
    if (!detail?.relative) return;
    const q = textFilter.trim();
    if (!q) {
      resetSearch();
      setSearchLoading(false);
      return;
    }
    const token = ++searchTokenRef.current;
    setSearchLoading(true);
    setError(null);
    try {
      const res = await searchRecordingNetwork(detail.relative, q, {
        text_side: opts?.textSide ?? textSide,
        text_in: opts?.textIn ?? textIn,
      });
      if (token !== searchTokenRef.current) return;
      setMatchedIds(new Set(res.request_ids || []));
      setMatchInById(res.match_in || {});
    } catch (e) {
      if (token === searchTokenRef.current) fail(e);
    } finally {
      if (token === searchTokenRef.current) setSearchLoading(false);
    }
  }

  const rerunSearch = (opts: Parameters<typeof runNetworkSearch>[0]) => {
    if (textFilter.trim()) void runNetworkSearch(opts);
  };

  const pageSegments = useMemo(() => groupRequestsByPage(detail?.network?.requests || []), [detail]);
  const viewParam = searchParams.get("view");
  type RecordingView = "timeline" | "pages" | "full";
  const recordingView: RecordingView =
    viewParam === "full" || !pageSegments.length ? "full" : viewParam === "pages" ? "pages" : "timeline";

  useEffect(() => {
    setPageIndex(0);
  }, [openPath]);

  const setRecordingView = (next: RecordingView) =>
    setParams((p) => (next === "timeline" ? p.delete("view") : p.set("view", next)));

  const viewSwitch =
    pageSegments.length > 0 ? (
      <div className="seg mb-3" role="group" aria-label="Recording view">
        {([["timeline", "Timeline"], ["pages", "Pages"], ["full", "All requests"]] as const).map(([id, label]) => (
          <button
            key={id}
            type="button"
            className={recordingView === id ? "seg-item seg-item-on" : "seg-item"}
            aria-pressed={recordingView === id}
            onClick={() => setRecordingView(id)}
          >
            {label}
          </button>
        ))}
      </div>
    ) : null;

  const networkRows = useMemo(() => {
    const reqs = detail?.network?.requests || [];
    const sign = timeSort === "desc" ? -1 : 1;
    return reqs
      .filter((r) => rowMatchesTypeFilter(r, typeFilter) && (!matchedIds || matchedIds.has(r.request_id)))
      .sort((a, b) => sign * ((a.wall_time ?? 0) - (b.wall_time ?? 0)));
  }, [detail, matchedIds, typeFilter, timeSort]);

  const safePageIndex = pageSegments.length
    ? Math.min(pageIndex, pageSegments.length - 1)
    : 0;
  const currentPage = pageSegments[safePageIndex] || null;
  const pagesMode = recordingView === "pages" && Boolean(detail?.relative);

  const inspectRows = useMemo(() => {
    if (!pagesMode || !currentPage) return networkRows;
    const ids = new Set(currentPage.requests.map((r) => r.request_id));
    return networkRows.filter((r) => ids.has(r.request_id));
  }, [pagesMode, currentPage, networkRows]);

  useEffect(() => {
    const id = inspect.selectedId;
    if (pagesMode && id && currentPage && !currentPage.requests.some((r) => r.request_id === id)) {
      inspect.clear();
    }
  }, [pagesMode, currentPage, inspect.selectedId, inspect.clear]);

  const recShotSrc = useCallback(
    (kind: "viewport" | "full", requestId: string | null) =>
      recPathRef.current ? recordingScreenshotUrl(recPathRef.current, { request_id: requestId, kind }) : null,
    [],
  );

  const capture = useCapturePreview({
    rows: detail?.network?.requests || [],
    selectedId: inspect.selectedId,
    selectedDetail: inspect.netDetail,
    emptyBodyMessage: EMPTY_BODY,
    shots: { srcForKind: recShotSrc },
  });

  async function onDelete(relative: string) {
    if (!window.confirm("Delete this recording?")) return;
    try {
      await deleteRecording(relative);
      if (openPath === relative) closeDetail();
      await refreshList(listLimit);
    } catch (e) {
      fail(e);
    }
  }

  function toggleSelect(rel: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(rel)) next.delete(rel);
      else next.add(rel);
      return next;
    });
  }

  async function onBulkDelete() {
    const paths = [...selected];
    if (!paths.length) return;
    if (!window.confirm(`Delete ${paths.length} selected recording(s)?`)) return;
    try {
      const res = await bulkDeleteRecordings(paths);
      const skipped = (res.skipped || []).length;
      const errs = (res.errors || []).length;
      if (skipped || errs) setError(`Deleted ${res.deleted_count}. Skipped ${skipped}. Errors: ${errs}.`);
      await refreshList(listLimit);
    } catch (e) {
      fail(e);
    }
  }

  async function onPrune() {
    const n = Number.parseInt(keepN, 10);
    if (!Number.isFinite(n) || n < 0) {
      setError("Keep last N must be a non-negative integer");
      return;
    }
    const profile = profileFilter.trim() || undefined;
    const scope = profile
      ? `profile “${profile}” (keep the newest ${n})`
      : `every profile (keep the newest ${n} each)`;
    if (!window.confirm(`Prune recordings for ${scope}?`)) return;
    try {
      const res = await pruneRecordings({ keep: n, profile });
      setError(null);
      window.alert(`Removed ${res.removed} recording(s).`);
      await refreshList(listLimit);
    } catch (e) {
      fail(e);
    }
  }

  const profileName = detail?.session?.profile || detail?.profile || null;

  const inspector = (
    <NetworkRequestInspector
      rows={inspectRows}
      capture={capture}
      selectedId={inspect.selectedId}
      onSelectRow={(row) => void selectRequest(row)}
      textFilter={textFilter}
      onTextFilterChange={setTextFilter}
      onTextFilterSubmit={() => void runNetworkSearch()}
      textSide={textSide}
      onTextSideChange={(v) => {
        setTextSide(v);
        rerunSearch({ textSide: v });
      }}
      textIn={textIn}
      onTextInChange={(v) => {
        setTextIn(v);
        rerunSearch({ textIn: v });
      }}
      urlContains={urlContains}
      onUrlContainsChange={setUrlContains}
      matchInById={matchInById}
      onClearSearchFilters={() => {
        setTextSide("all");
        setTextIn("all");
        setUrlContains("");
        setTypeFilter("all");
        rerunSearch({ textSide: "all", textIn: "all" });
      }}
      typeFilter={typeFilter}
      onTypeFilterChange={setTypeFilter}
      typeFiltersDisabled={searchLoading}
      emptyMessage={
        searchLoading
          ? "searching…"
          : `No matching requests ${pagesMode ? "on this page" : "in this recording"}.`
      }
      timeSort={timeSort}
      onToggleTimeSort={() => setTimeSort((s) => (s === "desc" ? "asc" : "desc"))}
      netDetail={inspect.netDetail}
      netExport={inspect.netExport}
      netTab={inspect.netTab}
      onNetTabChange={inspect.setNetTab}
      sessionCookies={sessionExport?.cookies}
      onCopyExport={() => void inspect.copyTemplate()}
      copyMessage={inspect.copyMessage}
    />
  );

  return (
    <div className="p-6 text-sm max-w-6xl mx-auto">
      {!openPath ? (
        <div className="flex flex-wrap items-end justify-between gap-3 mb-4">
          <div>
            <h1 className="page-title mb-1">Recordings</h1>
            <p className="text-xs text-slate-400">Saved browser sessions: network, screenshots and cookies.</p>
            {usage ? (
              <p className="text-xs text-slate-300 mt-2">
                Total disk: {fmtBytes(usage.total_bytes)} · {usage.count} on disk · showing {rows.length}
                {ofTotal}
                {usage.by_profile?.length ? (
                  <span className="text-slate-500">
                    {" · profiles: "}
                    {usage.by_profile.slice(0, 4).map((p) => `${p.profile} ${fmtBytes(p.bytes)}`).join(", ")}
                  </span>
                ) : null}
              </p>
            ) : null}
          </div>
          <div className="flex flex-wrap gap-2 items-center">
            <input
              value={profileFilter}
              onChange={(e) => {
                const v = e.target.value;
                setParams((p) => (v.trim() ? p.set("profile", v) : p.delete("profile")));
              }}
              placeholder="Filter profile"
              aria-label="Filter by profile"
              className="input-chrome px-2 py-1 text-xs text-slate-200 w-40"
            />
            <select
              value={order}
              onChange={(e) => setOrder(e.target.value === "newest" ? "newest" : "size")}
              className="input-chrome px-2 py-1 text-xs text-slate-200"
              aria-label="Sort"
            >
              <option value="newest">Newest first</option>
              <option value="size">Largest first</option>
            </select>
            <button type="button" onClick={() => void refreshList(listLimit)} disabled={loading} className="btn-ghost">
              {loading ? "Loading…" : "Refresh"}
            </button>
          </div>
        </div>
      ) : (
        <div className="mb-4">
          <button type="button" onClick={closeDetail} className="text-xs text-slate-400 hover:text-slate-100">
            ← All recordings
          </button>
          <h1 className="text-lg font-semibold font-mono text-slate-100 truncate mt-1" title={openPath}>
            {openPath}
          </h1>
          {detailLoading && <p className="text-xs text-slate-500 mt-1">Loading…</p>}
          {detail?.relative === openPath && (
            <p className="text-xs text-slate-400 mt-1">
              {fmtBytes(detail.bytes)}
              {` · ${detail.request_count} requests · ${detail.cookie_count} cookies`}
              {profileName ? ` · @${profileName}` : " · anonymous"}
            </p>
          )}
        </div>
      )}

      {error && <div className="banner-bad mb-3">{error}</div>}

      {!openPath && (
        <div className="space-y-2">
          <div className="flex flex-wrap gap-2 items-center text-xs">
            <button type="button" className="btn-ghost btn-sm" onClick={() => setSelected(new Set(rows.map((r) => r.relative)))}>
              Select shown
            </button>
            <button type="button" className="btn-ghost btn-sm" onClick={() => setSelected(new Set())}>
              Clear
            </button>
            <button type="button" disabled={!selected.size} className="btn-danger btn-sm" onClick={() => void onBulkDelete()}>
              Delete selected ({selected.size})
            </button>
            <span className="ml-auto flex items-center gap-2">
              <label htmlFor="rec-keep" className="text-slate-400">Keep newest</label>
              <input
                id="rec-keep"
                value={keepN}
                onChange={(e) => setKeepN(e.target.value)}
                className="input-chrome px-2 py-1 w-16 text-slate-200"
                inputMode="numeric"
              />
              <button
                type="button"
                className="btn-ghost btn-sm"
                onClick={() => void onPrune()}
                title="Delete older recordings, keeping the newest N per profile"
              >
                Prune
              </button>
            </span>
          </div>
          <div className="surface overflow-x-auto">
            <table className="w-full text-xs">
              <thead className="text-slate-400 text-left">
                <tr>
                  <th className="px-2 py-2 w-8">
                    <span className="sr-only">Select</span>
                  </th>
                  {["When", "Size", "Profile", "Requests"].map((h) => (
                    <th key={h} className="px-2 py-2 font-medium">{h}</th>
                  ))}
                  <th className="px-2 py-2" />
                </tr>
              </thead>
              <tbody>
                {rows.length === 0 && !loading && (
                  <tr>
                    <td colSpan={6} className="px-3 py-6 text-slate-500">
                      No recordings yet — stop a capture or use Save recording on a browser.
                    </td>
                  </tr>
                )}
                {rows.map((r) => (
                  <tr
                    key={r.relative}
                    className="border-t border-border/60 hover:bg-panel-2/60 cursor-pointer"
                    onClick={() => openRecording(r.relative)}
                  >
                    <td className="px-2 py-1.5">
                      <input
                        type="checkbox"
                        aria-label={`Select ${r.relative}`}
                        checked={selected.has(r.relative)}
                        onChange={() => toggleSelect(r.relative)}
                        onClick={(e) => e.stopPropagation()}
                      />
                    </td>
                    <td className="px-2 py-1.5 text-slate-300 whitespace-nowrap">{fmtWhen(r.finished_at || r.created_at)}</td>
                    <td className="px-2 py-1.5 text-slate-300 whitespace-nowrap tabular-nums">{fmtBytes(r.bytes)}</td>
                    <td className="px-2 py-1.5 text-slate-200">{r.profile || "anonymous"}</td>
                    <td className="px-2 py-1.5 text-slate-300 tabular-nums">{r.request_count}</td>
                    <td className="px-2 py-1.5 text-right whitespace-nowrap">
                      {}
                      <button type="button" className="link-accent mr-3">Open</button>
                      <button
                        type="button"
                        className="text-red-400 hover:underline"
                        onClick={(e) => {
                          e.stopPropagation();
                          void onDelete(r.relative);
                        }}
                      >
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {hasMore && (
            <div className="pt-2">
              <button type="button" className="btn-ghost btn-sm" disabled={loadingMore || loading} onClick={showMore}>
                {loadingMore ? "Loading…" : `Show more (${rows.length}${ofTotal})`}
              </button>
            </div>
          )}
        </div>
      )}

      {openPath && (
        <div className="space-y-3">
          {detail && !detailLoading && (
            <CookieJarPanel cookies={sessionExport?.cookies} emptyMessage="no jar stored" />
          )}

          {!hasNetwork && detail && !detailLoading && (
            <p className="text-xs text-slate-500 border border-border/50 rounded px-3 py-2">
              No network capture in this recording.
            </p>
          )}

          {(hasNetwork || !detail) && viewSwitch}
          {(hasNetwork || !detail) &&
            (recordingView === "timeline" && detail?.relative ? (
              <RecordingTimeline
                pages={pageSegments}
                screenshots={detail.screenshots || []}
                recordingPath={detail.relative}
                onOpen={(i) => {
                  setPageIndex(i);
                  setRecordingView("pages");
                }}
              />
            ) : pagesMode && detail?.relative ? (
              <RecordingPagesView
                pages={pageSegments}
                pageIndex={safePageIndex}
                onPageIndex={setPageIndex}
                screenshots={detail.screenshots || []}
                recordingPath={detail.relative}
                selectedId={inspect.selectedId}
              >
                {inspector}
              </RecordingPagesView>
            ) : (
              inspector
            ))}
        </div>
      )}

      <div className="mt-6 text-xs text-slate-500">
        <Link to="/" className="hover:text-slate-300">← Pool</Link>
      </div>
    </div>
  );
}
