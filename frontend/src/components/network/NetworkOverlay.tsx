import { useEffect, type ReactNode } from "react";


export type NetworkChrome = "closed" | "min" | "max";

type Props = {
  chrome: NetworkChrome;
  title?: string;
  subtitle?: string | null;
  requestCount?: number;
  onMinimize: () => void;
  onMaximize: () => void;
  onClose: () => void;
  children: ReactNode;
};

export default function NetworkOverlay({
  chrome,
  title = "Network",
  subtitle,
  requestCount,
  onMinimize,
  onMaximize,
  onClose,
  children,
}: Props) {
  useEffect(() => {
    if (chrome !== "max") return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") {
        e.preventDefault();
        onMinimize();
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [chrome, onMinimize]);

  if (chrome === "closed") return null;

  if (chrome === "min") {
    return (
      <div className="absolute bottom-2 left-2 right-2 z-40 flex items-center gap-2 rounded border border-border bg-panel/95 px-3 py-1.5 shadow-chrome text-xs">
        <span className="text-slate-200 truncate">
          {title}
          {typeof requestCount === "number" ? ` · ${requestCount}` : ""}
          {subtitle ? ` · ${subtitle}` : ""}
        </span>
        <div className="ml-auto flex items-center gap-1 shrink-0">
          <button type="button" className="btn-ghost btn-sm" onClick={onMaximize}>maximize</button>
          <button type="button" className="btn-ghost btn-sm" onClick={onClose}>close</button>
        </div>
      </div>
    );
  }

  return (
    <>
      <div className="absolute inset-0 z-40 bg-black/40" aria-hidden />
      <div
        className="absolute inset-4 z-40 flex flex-col min-h-0 rounded-lg border border-border bg-[var(--bg)] shadow-chrome overflow-hidden"
        role="dialog"
        aria-label={title}
      >
        <div className="flex items-center gap-2 shrink-0 px-3 py-1.5 border-b border-border bg-panel/95 text-xs">
          <span className="text-slate-100 truncate">
            {title}
            {subtitle ? <span className="text-slate-400"> · {subtitle}</span> : null}
          </span>
          <div className="ml-auto flex items-center gap-1 shrink-0">
            <button type="button" className="btn-ghost btn-sm" onClick={onMinimize}>minimize</button>
            <button type="button" className="btn-ghost btn-sm" onClick={onClose}>close</button>
          </div>
        </div>
        <div className="flex-1 min-h-0 overflow-hidden p-3">{children}</div>
      </div>
    </>
  );
}
