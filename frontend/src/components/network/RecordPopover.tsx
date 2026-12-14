import ConnectionPathChip from "../ConnectionPathChip";
import Popover from "../Popover";
import type { ConnectionPath } from "../../connectionPath";

type Props = {
  networkCapturing: boolean;
  requestCount?: number;
  busy?: boolean;
  disabled?: boolean;
  onRecord: () => void;
  onStop: () => void;
  connectionPath?: ConnectionPath | null;
};

export default function RecordPopover({
  networkCapturing: live,
  requestCount,
  busy = false,
  disabled = false,
  onRecord,
  onStop,
  connectionPath,
}: Props) {
  return (
    <div className={`toolbar-seg${live ? " border-bad/50" : ""}`}>
      <button
        type="button"
        disabled={busy || (!live && disabled)}
        aria-pressed={live}
        title={live ? "Stop capturing" : "Start network capture"}
        onClick={live ? onStop : onRecord}
        className={`toolbar-seg-item gap-1.5${live ? " btn-toolbar-danger" : ""}`}
      >
        {live ? (
          <span className="h-1.5 w-1.5 rounded-full rec-dot animate-pulse motion-reduce:animate-none" aria-hidden />
        ) : null}
        record
      </button>
      <Popover
        label="▾"
        title="Record settings"
        ariaLabel="Record settings"
        className="toolbar-seg-item"
        panelClassName="w-[min(22rem,calc(100vw-2rem))] space-y-2"
      >
        {live && requestCount != null ? (
          <p role="status" aria-live="polite" className="text-[11px] text-slate-500">{requestCount} req</p>
        ) : null}
        <p className="text-[11px] text-slate-400">
          Start Record to capture network traffic and a screenshot of each page.
        </p>
        <div className="pt-1 border-t border-border/60 space-y-1">
          <p className="text-[11px] text-slate-500">traffic path</p>
          <ConnectionPathChip path={connectionPath} />
        </div>
      </Popover>
    </div>
  );
}
