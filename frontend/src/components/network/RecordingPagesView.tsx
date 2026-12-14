import { useEffect, useState, type ReactNode } from "react";
import { recordingScreenshotUrl, type RecordingScreenshotIndex } from "../../api";
import type { PageSegment } from "./pages";
import { shortUrl } from "./shortUrl";

type ShotKind = "viewport" | "full";

export default function RecordingPagesView({
  pages,
  pageIndex,
  onPageIndex,
  screenshots,
  recordingPath,
  selectedId,
  children,
}: {
  pages: PageSegment[];
  pageIndex: number;
  onPageIndex: (index: number) => void;
  screenshots: RecordingScreenshotIndex[];
  recordingPath: string;
  selectedId: string | null;
  children: ReactNode;
}) {
  const page = pages[pageIndex] || null;
  const shot = page ? screenshots.find((s) => s.request_id === page.pageId) : undefined;
  const hasViewport = Boolean(shot?.has_viewport);
  const hasFull = Boolean(shot?.has_full);
  const showShot = Boolean(page) && !selectedId;

  const [shotKind, setShotKind] = useState<ShotKind>("viewport");
  const [imgFailed, setImgFailed] = useState(false);

  useEffect(() => {
    setShotKind(hasViewport ? "viewport" : "full");
    setImgFailed(false);
  }, [page?.pageId, hasViewport]);

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const t = e.target as HTMLElement | null;
      const tag = (t?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || t?.isContentEditable) return;
      if (e.key === "ArrowLeft") {
        e.preventDefault();
        if (pageIndex > 0) onPageIndex(pageIndex - 1);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        if (pageIndex < pages.length - 1) onPageIndex(pageIndex + 1);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pageIndex, pages.length, onPageIndex]);

  if (!page) return <p className="text-xs text-slate-500">No pages in this recording.</p>;

  const kind: ShotKind = hasFull && shotKind === "full" ? "full" : "viewport";
  const shotSrc =
    recordingPath && (kind === "full" || hasViewport)
      ? recordingScreenshotUrl(recordingPath, { request_id: page.pageId, kind })
      : null;

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="btn-ghost btn-sm"
          disabled={pageIndex <= 0}
          onClick={() => onPageIndex(pageIndex - 1)}
        >
          prev
        </button>
        <span className="text-xs text-slate-300">Page {pageIndex + 1} / {pages.length}</span>
        <button
          type="button"
          className="btn-ghost btn-sm"
          disabled={pageIndex >= pages.length - 1}
          onClick={() => onPageIndex(pageIndex + 1)}
        >
          next
        </button>
        <span className="text-xs text-slate-500 truncate max-w-[28rem]" title={page.pageUrl}>
          {shortUrl(page.pageUrl)}
        </span>
        {showShot && hasViewport && hasFull ? (
          <select
            className="input-chrome px-1 py-0.5 text-[11px] text-slate-200 ml-2"
            value={shotKind}
            onChange={(e) => setShotKind(e.target.value === "full" ? "full" : "viewport")}
          >
            <option value="viewport">viewport</option>
            <option value="full">full page</option>
          </select>
        ) : null}
      </div>

      {showShot ? (
        <div className="border border-border rounded bg-bg p-2 min-h-[16rem] flex flex-col">
          {shotSrc && !imgFailed ? (
            <img
              src={shotSrc}
              alt={kind === "full" ? "Full-page screenshot" : "Viewport screenshot"}
              className="w-full flex-1 max-h-[28rem] object-contain bg-black/40 rounded"
              onError={() => setImgFailed(true)}
            />
          ) : (
            <p className="text-xs text-slate-500 p-3">No screenshot for this page.</p>
          )}
        </div>
      ) : null}

      {children}
    </div>
  );
}
