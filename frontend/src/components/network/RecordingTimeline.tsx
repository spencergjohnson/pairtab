import { recordingScreenshotUrl, type RecordingScreenshotIndex } from "../../api";
import type { PageSegment } from "./pages";
import { shortUrl } from "./shortUrl";


function offsetLabel(t: number | null, t0: number | null): string {
  if (t == null || t0 == null) return "";
  const s = Math.max(0, Math.round(t - t0));
  const m = Math.floor(s / 60);
  return `+${m}:${String(s % 60).padStart(2, "0")}`;
}

function clockLabel(t: number | null): string {
  return t == null ? "" : new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}


export default function RecordingTimeline({
  pages,
  screenshots,
  recordingPath,
  onOpen,
}: {
  pages: PageSegment[];
  screenshots: RecordingScreenshotIndex[];
  recordingPath: string;
  onOpen: (index: number) => void;
}) {
  const byId = new Map(screenshots.map((s) => [s.request_id, s]));
  const t0 = pages.find((p) => p.wallTime != null)?.wallTime ?? null;

  if (!pages.length) {
    return <p className="text-xs text-slate-500">No page loads in this recording.</p>;
  }

  return (
    <ol className="space-y-3" aria-label="Page loads">
      {pages.map((page, i) => {
        const shot = byId.get(page.pageId);
        const kind = shot?.has_full ? "full" : shot?.has_viewport ? "viewport" : null;
        const layers = [shot?.has_viewport && "screenshot", shot?.has_full && "full page"].filter(Boolean) as string[];
        return (
          <li key={page.pageId} className="surface flex flex-col sm:flex-row gap-3 p-3 hover:border-accent">
            <button
              type="button"
              onClick={() => onOpen(i)}
              aria-label={`Open page ${i + 1}`}
              className="shrink-0 text-left rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
            >
              <div className="w-full sm:w-56 h-36 rounded border border-border bg-bg overflow-hidden">
                {kind ? (
                  <img
                    src={recordingScreenshotUrl(recordingPath, { request_id: page.pageId, kind })}
                    alt={`Page ${i + 1}: ${shortUrl(page.pageUrl, 60)}`}
                    loading="lazy"
                    className="w-full h-full object-cover object-top"
                  />
                ) : (
                  <span className="flex h-full items-center justify-center text-xs text-slate-500">
                    no screenshot
                  </span>
                )}
              </div>
            </button>
            <div className="min-w-0 flex-1 space-y-1.5">
              <button
                type="button"
                onClick={() => onOpen(i)}
                className="block w-full text-left space-y-1.5 rounded focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent"
              >
                <div className="flex items-baseline gap-2 text-xs text-slate-400 tabular-nums">
                  <span className="font-semibold text-slate-200">#{i + 1}</span>
                  <span>{offsetLabel(page.wallTime, t0)}</span>
                  <span>{clockLabel(page.wallTime)}</span>
                </div>
                <div className="text-sm text-slate-200 break-all line-clamp-2" title={page.pageUrl}>
                  {shortUrl(page.pageUrl, 140)}
                </div>
                <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                  <span>{page.requests.length} requests</span>
                  {layers.map((l) => <span key={l} className="chip">{l}</span>)}
                </div>
              </button>
            </div>
          </li>
        );
      })}
    </ol>
  );
}
