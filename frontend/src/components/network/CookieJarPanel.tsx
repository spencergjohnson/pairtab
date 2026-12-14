import { useMemo, useState } from "react";
import { copyText } from "../../copyText";
import { fmtWhen } from "../../format";
import { asCookieHeader, type CookieRow } from "./cookieJar";

type Props = {
  cookies: CookieRow[] | null | undefined;
  loading?: boolean;
  emptyMessage?: string;

  defaultOpen?: boolean;
};


export default function CookieJarPanel({
  cookies,
  loading = false,
  emptyMessage = "no cookies yet",
  defaultOpen = false,
}: Props) {
  const [open, setOpen] = useState(defaultOpen);
  const [q, setQ] = useState("");
  const [msg, setMsg] = useState<string | null>(null);

  const list = cookies || [];
  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    if (!needle || !open) return list;
    return list.filter((c) => [c.name, c.value, c.domain, c.path].some((s) => (s || "").toLowerCase().includes(needle)));
  }, [list, q, open]);

  async function copy(text: string, label: string) {
    const result = await copyText(text);
    setMsg(result.ok ? `copied ${label}` : result.reason);
  }

  const toggle = (
    <button
      type="button"
      aria-expanded={open}
      onClick={() => setOpen((o) => !o)}
      className="text-[11px] uppercase tracking-wide text-slate-500 hover:text-slate-300"
    >
      Cookies{list.length ? ` · ${list.length}` : ""}
      <span className="ml-1 text-slate-600" aria-hidden>{open ? "▴" : "▾"}</span>
    </button>
  );

  const search = (
    <input
      type="search"
      value={q}
      onChange={(e) => setQ(e.target.value)}
      placeholder="Search name / domain / value"
      className="input-chrome px-2 py-0.5 text-xs w-48"
    />
  );

  const actions = (
    <>
      <button
        type="button"
        disabled={filtered.length === 0}
        onClick={() => void copy(asCookieHeader(filtered), "Cookie header")}
        className="btn-ghost btn-sm"
      >
        copy Cookie
      </button>
      <button
        type="button"
        disabled={filtered.length === 0}
        onClick={() => void copy(JSON.stringify(filtered, null, 2), "JSON")}
        className="btn-ghost btn-sm"
      >
        copy JSON
      </button>
      {msg ? <span className="text-xs text-ok">{msg}</span> : null}
      {loading ? <span className="text-xs text-slate-500">loading…</span> : null}
    </>
  );

  const tableOrEmpty =
    filtered.length === 0 ? (
      <p className="text-xs text-slate-500">{emptyMessage}</p>
    ) : (
      <div className="overflow-auto max-h-48 border border-border/50 rounded">
        <table className="w-full text-xs text-left table-fixed">
          <thead className="bg-panel text-slate-400 sticky top-0">
            <tr>
              <th className="px-2 py-1 w-[20%]">name</th>
              <th className="px-2 py-1 w-[32%]">value</th>
              <th className="px-2 py-1 hidden lg:table-cell w-[16%]">domain</th>
              <th className="px-2 py-1 hidden lg:table-cell w-[10%]">path</th>
              <th className="px-2 py-1 hidden lg:table-cell w-[14%]">expires</th>
              <th className="px-2 py-1 hidden lg:table-cell w-[8%]">flags</th>
            </tr>
          </thead>
          <tbody>
            {filtered.map((c, i) => (
              <tr key={`${c.domain}-${c.name}-${i}`} className="border-t border-border/40">
                <td className="px-2 py-1 text-slate-300 font-mono truncate">{c.name}</td>
                <td className="px-2 py-1 text-slate-200 font-mono">
                  <button
                    type="button"
                    className="text-left hover:text-sky-300 w-full truncate block"
                    title={c.value || "Copy value"}
                    onClick={() => void copy(c.value, c.name)}
                  >
                    {c.value || "—"}
                  </button>
                </td>
                <td className="px-2 py-1 text-slate-400 hidden lg:table-cell font-mono truncate">
                  {c.domain || "—"}
                </td>
                <td className="px-2 py-1 text-slate-400 hidden lg:table-cell font-mono truncate">
                  {c.path || "/"}
                </td>
                <td className="px-2 py-1 text-slate-500 hidden lg:table-cell whitespace-nowrap truncate">
                  {fmtWhen(c.expires, "session")}
                </td>
                <td className="px-2 py-1 text-slate-500 hidden lg:table-cell whitespace-nowrap truncate">
                  {[c.secure && "Secure", c.httpOnly && "HttpOnly", c.sameSite].filter(Boolean).join(" ") || "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );

  return (
    <div className="border border-border rounded p-3 space-y-2 bg-panel/30">
      <div className="flex flex-wrap items-center gap-2">
        {toggle}
        {open ? <span className="ml-auto">{search}</span> : <span className="ml-auto" />}
        {actions}
      </div>
      {open ? tableOrEmpty : null}
    </div>
  );
}
