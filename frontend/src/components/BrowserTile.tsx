import { useEffect, useState, type MouseEvent } from "react";
import { Link } from "react-router-dom";
import { isAssistAttention, snapshotUrl, type Browser } from "../api";
import { browserStatus, terminateBrowser } from "../browser";

const REFRESH_MS = 2000;

function StatusBadge({ b }: { b: Browser }) {
  const [cls, label] = browserStatus(b);
  return <span className={`px-2 py-0.5 text-xs font-semibold rounded ${cls}`}>{label}</span>;
}

export default function BrowserTile({ browser }: { browser: Browser }) {
  const [bust, setBust] = useState(0);
  const [terminating, setTerminating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const t = setInterval(() => setBust((n) => n + 1), REFRESH_MS);
    return () => clearInterval(t);
  }, []);
  const src = `${snapshotUrl(browser.id, 480)}&_b=${bust}`;
  const captcha = isAssistAttention(browser.attention);
  const canTerminate = !browser.leased && (browser.state === "ready" || browser.state === "failed");

  async function onTerminate(e: MouseEvent) {
    e.preventDefault();
    e.stopPropagation();
    if (terminating) return;
    setTerminating(true);
    setError(null);
    try {
      if (!(await terminateBrowser(browser))) setTerminating(false);
    } catch (err) {
      setError(String(err));
      setTerminating(false);
    }
  }

  return (
    <Link to={`/browser/${browser.id}`} className={`group block tile-chrome ${captcha ? "tile-alert" : ""}`}>
      <div className="aspect-video bg-black overflow-hidden flex items-center justify-center relative">
        <img
          src={src}
          alt={`browser ${browser.id}`}
          className="w-full h-full object-cover opacity-90 group-hover:opacity-100 transition"
          onError={(e) => {
            e.currentTarget.style.opacity = "0.2";
          }}
        />
        {captcha && (
          <div className="absolute inset-x-0 top-0 status-attention text-xs font-semibold text-center py-1 animate-pulse motion-reduce:animate-none">
            needs you — open to solve
          </div>
        )}
        {canTerminate && (
          <button
            type="button"
            onClick={onTerminate}
            disabled={terminating}
            title="Stop and remove the container"
            className="absolute top-2 right-2 px-2 py-1 text-xs rounded status-attention hover:brightness-110 opacity-0 group-hover:opacity-100 focus:opacity-100 disabled:opacity-60"
          >
            {terminating ? "…" : "terminate"}
          </button>
        )}
      </div>
      <div className="px-3 py-2 flex items-center justify-between border-t border-border/70">
        <div>
          <div className="text-sm">
            #{browser.id}
            {browser.profile && <span className="ml-2 text-accent text-xs">@{browser.profile}</span>}
            {browser.proxy && <span className="ml-2 text-slate-400 text-xs">· {browser.proxy}</span>}
          </div>
          <div className="text-xs text-slate-500 font-mono">
            {browser.container_name}
            {browser.geo?.timezone && (
              <span className="ml-2 text-slate-400">
                · {browser.geo.city || browser.geo.region || "geo"}{" "}
                {browser.geo.timezone}
                {browser.geo.proxy_geo_stale ? " (stale)" : ""}
              </span>
            )}
          </div>
          {error && <div className="text-xs text-bad mt-1">{error}</div>}
        </div>
        <StatusBadge b={browser} />
      </div>
    </Link>
  );
}
