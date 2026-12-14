import { useEffect, useMemo, useRef, useState } from "react";
import { detectBodyKind } from "./bodyKind";
import { downloadCapturedBody, downloadDisabledReason } from "./downloadCapturedBody";
import ResponseBodyViewer, { FindBar, HighlightedPre, JsonTreeViewer } from "./ResponseBodyViewer";
import { findRanges, prettyJsonOrRaw, wrapIndex } from "./textFind";

export type PreviewTab = "raw" | "viewport" | "full";
export type ShotKind = "viewport" | "full";

function ErrorRetry({ error, onRetry }: { error: string; onRetry?: () => void }) {
  return (
    <div className="text-xs text-red-400 space-x-2">
      <span>{error}</span>
      {onRetry ? <button type="button" className="underline text-slate-300" onClick={onRetry}>retry</button> : null}
    </div>
  );
}

export type CapturePreviewProps = {
  selectedId: string | null;

  selectedIsPage: boolean;
  rawBody: string;
  rawContentType?: string | null;
  rawBaseUrl?: string | null;
  rawBodyBase64?: boolean;
  emptyBodyMessage?: string;

  pageCaption?: string | null;
  shots: {
    available: boolean;
    src?: string | null;
    srcForKind?: (kind: ShotKind) => string | null;
    loading?: boolean;
    error?: string | null;
    onRetry?: () => void;
    onKindChange?: (kind: ShotKind) => void;
  };
  fill?: boolean;
};

const TABS: [PreviewTab, string][] = [
  ["raw", "RAW"],
  ["viewport", "Viewport"],
  ["full", "Full page"],
];

const NO_SHOT = "No screenshot for this page.";

export default function CapturePreview({
  selectedId,
  selectedIsPage,
  rawBody,
  rawContentType,
  rawBaseUrl,
  rawBodyBase64 = false,
  emptyBodyMessage = "No response body stored.",
  pageCaption,
  shots,
  fill = false,
}: CapturePreviewProps) {
  const defaultTab: PreviewTab = selectedIsPage && shots.available ? "viewport" : "raw";
  const [tab, setTab] = useState<PreviewTab>(defaultTab);
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const [scrollTick, setScrollTick] = useState(0);
  const [imgFailed, setImgFailed] = useState(false);
  const findRef = useRef<HTMLInputElement>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const isShot = tab !== "raw";

  useEffect(() => {
    setTab(defaultTab);
    setQuery("");
    setIndex(0);
    setScrollTick(0);
    setImgFailed(false);
  }, [selectedId, defaultTab]);

  useEffect(() => {
    if (tab !== "raw") {
      setImgFailed(false);
      shots.onKindChange?.(tab);
    }
  }, [tab, shots.onKindChange, selectedId]);

  const kind = useMemo(() => detectBodyKind(rawBody || "", rawContentType), [rawBody, rawContentType]);
  const rawText = useMemo(() => (kind === "json" ? prettyJsonOrRaw(rawBody || "") : rawBody || ""), [kind, rawBody]);
  const rawRanges = useMemo(() => findRanges(rawText, query), [rawText, query]);

  useEffect(() => {
    setIndex(0);
    setScrollTick((t) => t + 1);
  }, [query, tab]);

  const findIndex = wrapIndex(index, rawRanges.length);

  function step(delta: number) {
    if (rawRanges.length <= 0) return;
    setIndex(wrapIndex(findIndex + delta, rawRanges.length));
    setScrollTick((t) => t + 1);
  }

  useEffect(() => {
    const el = rootRef.current;
    if (!el) return;
    function onKey(e: KeyboardEvent) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") {
        if (tab !== "raw") return;
        e.preventDefault();
        findRef.current?.focus();
        findRef.current?.select();
      }
      if (e.key === "Escape" && query) {
        e.preventDefault();
        setQuery("");
        setIndex(0);
      }
    }
    el.addEventListener("keydown", onKey);
    return () => el.removeEventListener("keydown", onKey);
  }, [tab, query]);

  if (!selectedId) {
    return (
      <div className="border border-border rounded p-3 bg-bg text-xs text-slate-500">
        Select a request to inspect the response.
      </div>
    );
  }

  const downloadWhy = downloadDisabledReason(rawBody);
  const displaySrc = isShot ? (shots.srcForKind ? shots.srcForKind(tab) : shots.src) : null;
  const pane = fill ? "flex-1 min-h-0 overflow-hidden" : undefined;

  return (
    <div
      ref={rootRef}
      tabIndex={-1}
      className={`border border-border rounded p-3 bg-bg outline-none ${
        fill ? "flex flex-col h-full min-h-[16rem] gap-2" : "space-y-2"
      }`}
    >
      <div className="flex flex-wrap items-center gap-1 shrink-0" role="tablist" aria-label="Capture preview">
        {TABS.map(([id, label]) => {
          const off = id !== "raw" && !shots.available;
          return (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={tab === id}
              disabled={off}
              title={off ? NO_SHOT : undefined}
              onClick={() => setTab(id)}
              className={tab === id ? "chip chip-on" : "chip"}
            >
              {label}
            </button>
          );
        })}
        <button
          type="button"
          className="btn-ok btn-sm"
          disabled={Boolean(downloadWhy)}
          title={downloadWhy || "Download the captured response body"}
          onClick={() =>
            downloadCapturedBody({
              body: rawBody,
              contentType: rawContentType,
              base64: rawBodyBase64,
              url: rawBaseUrl,
              requestId: selectedId,
            })
          }
        >
          Download response
        </button>
        {!isShot ? (
          <div className="ml-auto">
            <FindBar
              query={query}
              onQuery={setQuery}
              count={rawRanges.length}
              index={Math.max(0, findIndex)}
              onStep={step}
              inputRef={findRef}
            />
          </div>
        ) : null}
      </div>

      {isShot && pageCaption ? (
        <div className="text-[11px] text-slate-500 truncate shrink-0" title={pageCaption}>
          {pageCaption}
        </div>
      ) : null}

      {tab === "raw" && (
        <div className={pane}>
          {!rawBody ? (
            <p className="text-xs text-slate-500">{emptyBodyMessage}</p>
          ) : query.trim() || kind === "html" || kind === "text" || kind === "javascript" ? (
            <HighlightedPre text={rawText} ranges={rawRanges} activeIndex={findIndex} scrollTick={scrollTick} />
          ) : kind === "json" ? (
            <JsonTreeViewer body={rawBody} fill={fill} />
          ) : (
            <ResponseBodyViewer body={rawBody} contentType={rawContentType} baseUrl={rawBaseUrl} fill={fill} />
          )}
        </div>
      )}

      {isShot && (
        <div className={pane}>
          {shots.loading ? (
            <p className="text-xs text-slate-500">loading screenshot…</p>
          ) : shots.error ? (
            <ErrorRetry error={shots.error} onRetry={shots.onRetry} />
          ) : displaySrc && !imgFailed ? (
            <img
              src={displaySrc}
              alt={tab === "full" ? "Full-page screenshot" : "Viewport screenshot"}
              className={`w-full ${fill ? "h-full" : "max-h-[420px]"} object-contain bg-black/40 rounded`}
              onError={() => setImgFailed(true)}
            />
          ) : (
            <p className="text-xs text-slate-500">{NO_SHOT}</p>
          )}
        </div>
      )}
    </div>
  );
}
