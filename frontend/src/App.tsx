import { useEffect, useRef, useState } from "react";
import { Routes, Route, Link, NavLink, useLocation, useMatch } from "react-router-dom";
import { HeaderSlotContext } from "./headerSlot";
import Dashboard from "./components/Dashboard";
import ProfilesPage from "./components/ProfilesPage";
import BrowserPage from "./components/BrowserPage";
import RecordingsPage from "./components/RecordingsPage";
import SettingsPage from "./components/SettingsPage";
import { isAssistAttention, tokenHeaders } from "./api";
import { useFleet } from "./useFleet";

function pageTitle(pathname: string): string {
  if (pathname.startsWith("/browser/")) {
    return `Browser #${pathname.split("/")[2] ?? ""}`;
  }
  if (pathname.startsWith("/profiles")) return "Profiles";
  if (pathname.startsWith("/recordings")) return "Recordings";
  if (pathname.startsWith("/settings")) return "Settings";
  return "Pool";
}

const NAV = [
  ["/", "Pool"],
  ["/profiles", "Profiles"],
  ["/recordings", "Recordings"],
  ["/settings", "Settings"],
] as const;

export default function App() {
  const { pathname } = useLocation();
  const { browsers } = useFleet();
  const attentionList = browsers.filter((b) => isAssistAttention(b.attention));
  const notifiedIds = useRef<Set<number>>(new Set());
  const permissionAsked = useRef(false);

  const [whoami, setWhoami] = useState<string>("");

  useEffect(() => {
    fetch("/v1/whoami", { headers: tokenHeaders() })
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d && typeof d.user === "string" && d.user !== "local") setWhoami(d.user);
      })
      .catch(() => {});
  }, []);

  // Desktop notification for each new captcha while the tab is hidden.
  useEffect(() => {
    const ids = new Set(attentionList.map((b) => b.id));
    for (const id of [...notifiedIds.current]) {
      if (!ids.has(id)) notifiedIds.current.delete(id);
    }

    for (const b of attentionList) {
      if (notifiedIds.current.has(b.id)) continue;
      notifiedIds.current.add(b.id);
      if (!document.hidden || typeof Notification === "undefined") continue;
      const fire = () => {
        try {
          new Notification(`CAPTCHA on browser #${b.id}`, {
            body: "Open the dashboard and solve in noVNC.",
            tag: `pairtab-captcha-${b.id}`,
          });
        } catch {

        }
      };
      if (Notification.permission === "granted") {
        fire();
      } else if (Notification.permission === "default" && !permissionAsked.current) {
        permissionAsked.current = true;
        void Notification.requestPermission().then((perm) => {
          if (perm === "granted" && document.hidden) fire();
        });
      }
    }
  }, [attentionList]);

  const baseTitle = pageTitle(pathname);
  useEffect(() => {
    document.title = attentionList.length > 0 ? `CAPTCHA · ${baseTitle}` : baseTitle;
  }, [attentionList.length, baseTitle]);

  const primary = attentionList[0];
  const browserMatch = useMatch("/browser/:id");
  const onThatBrowser = !!primary && browserMatch?.params.id === String(primary.id);
  const [headerSlot, setHeaderSlot] = useState<HTMLDivElement | null>(null);

  return (
    <HeaderSlotContext.Provider value={headerSlot}>
      <div className="h-full flex flex-col">
        <header className="chrome-header px-6 py-3 flex items-center gap-4 flex-nowrap overflow-x-auto shrink-0">
          <nav className="flex items-center gap-1 text-sm shrink-0">
            {NAV.map(([to, label]) => (
              <NavLink key={to} to={to} end={to === "/"} className="nav-chrome">
                {label}
              </NavLink>
            ))}
          </nav>
          <div className="ml-auto flex items-center gap-2 min-w-0">
            {primary && !onThatBrowser && (
              <Link
                to={`/browser/${primary.id}`}
                className="px-2 py-1 text-xs font-semibold rounded status-attention animate-pulse motion-reduce:animate-none hover:brightness-110 shrink-0"
              >
                CAPTCHA #{primary.id}
                {attentionList.length > 1 ? ` +${attentionList.length - 1}` : ""}
              </Link>
            )}
            <div ref={setHeaderSlot} className="min-w-0" />
            {whoami && (
              <span
                className="text-xs opacity-70 truncate max-w-[14rem] shrink-0"
                title={`Signed in via Cloudflare Access as ${whoami}`}
              >
                {whoami}
              </span>
            )}
          </div>
        </header>
        <main className="flex-1 min-h-0 overflow-auto">
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/profiles" element={<ProfilesPage />} />
            <Route path="/browser/:id" element={<BrowserPage />} />
            <Route path="/recordings" element={<RecordingsPage />} />
            <Route path="/settings" element={<SettingsPage />} />
          </Routes>
        </main>
      </div>
    </HeaderSlotContext.Provider>
  );
}
