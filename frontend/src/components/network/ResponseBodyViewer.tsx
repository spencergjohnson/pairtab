import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type Ref } from "react";
import { copyText } from "../../copyText";
import { detectBodyKind, toJsonPath } from "./bodyKind";
import { FIND_HIGHLIGHT_CAP, findRanges, wrapIndex, type FindRange } from "./textFind";
import { flightDataChunks, flightHtmlChunks, parseFlightBody, type FlightChunk } from "./flightParse";


const PREVIEW_LAYOUT_WIDTH = 1920;

const isFullDocument = (html: string) => /<html[\s>]/i.test(html || "");

/** Script-free srcdoc for a captured HTML body: frames and meta refresh can't navigate, <base> goes first. */
function buildHtmlSrcDoc(body: string, baseUrl?: string | null): string {
  let html = (body || "")
    .replace(/<script\b[^>]*>[\s\S]*?<\/script\s*>|<script\b[^>]*\/>/gi, "")
    .replace(/<noscript\b[^>]*>[\s\S]*?<\/noscript\s*>/gi, "")
    .replace(/<meta\b[^>]*\bhttp-equiv\s*=\s*(?:"refresh"|'refresh'|refresh)[^>]*>/gi, "")
    .replace(/<(iframe|frame|object|embed)\b([^>]*)>/gi, (_m, tag: string, attrs: string) =>
      `<${tag}${attrs.replace(/(^|\s)(src|srcdoc|data)\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+)/gi, "$1")}>`,
    );
  const base = baseUrl && /^https?:\/\//i.test(baseUrl) ? `<base href="${baseUrl.replace(/"/g, "&quot;")}">` : "";
  if (/<head[^>]*>/i.test(html)) html = html.replace(/<head([^>]*)>/i, `<head$1>${base}`);
  else if (/<html[^>]*>/i.test(html)) html = html.replace(/<html([^>]*)>/i, `<html$1><head>${base}<meta charset="utf-8"></head>`);
  else html = `<html><head>${base}<meta charset="utf-8"></head><body>${html}</body></html>`;
  return /^\s*<!DOCTYPE/i.test(html) ? html : `<!DOCTYPE html>\n${html.trim()}`;
}

const stack = (fill?: boolean) => (fill ? "flex flex-col h-full min-h-0 gap-2" : "space-y-2");
const pre = (fill?: boolean) =>
  `${fill ? "flex-1 min-h-0" : "max-h-80"} overflow-auto text-xs text-slate-300 whitespace-pre-wrap`;


function markRanges(
  text: string,
  ranges: FindRange[],
  active: number,
  activeRef?: Ref<HTMLElement>,
): ReactNode[] {
  const parts: ReactNode[] = [];
  let cursor = 0;
  ranges.forEach((r, i) => {
    if (r.start > cursor) parts.push(text.slice(cursor, r.start));
    parts.push(
      <mark
        key={`${r.start}-${i}`}
        ref={i === active ? activeRef : undefined}
        className={i === active ? "bg-[#FB923C] text-[#1F2328]" : "bg-[#FDE68A] text-[#1F2328]"}
      >
        {text.slice(r.start, r.end)}
      </mark>,
    );
    cursor = r.end;
  });
  if (cursor < text.length) parts.push(text.slice(cursor));
  return parts;
}

const PRE = "overflow-auto max-h-[28rem] h-full text-xs text-slate-300 whitespace-pre-wrap";


export function HighlightedPre({ text, ranges, activeIndex, scrollTick }: {
  text: string;
  ranges: FindRange[];
  activeIndex: number;
  scrollTick: number;
}) {
  const preRef = useRef<HTMLPreElement>(null);
  const markRef = useRef<HTMLElement>(null);

  useLayoutEffect(() => {
    const pre = preRef.current;
    const mark = markRef.current;
    if (!pre || !mark) return;
    const p = pre.getBoundingClientRect();
    const m = mark.getBoundingClientRect();
    pre.scrollTop += m.top - p.top - pre.clientHeight / 2 + m.height / 2;
  }, [text, ranges, activeIndex, scrollTick]);

  return <pre ref={preRef} className={PRE}>{markRanges(text, ranges, activeIndex, markRef)}</pre>;
}

export function FindBar({ query, onQuery, count, index, onStep, inputRef }: {
  query: string;
  onQuery: (q: string) => void;
  count: number;
  index: number;
  onStep: (delta: number) => void;
  inputRef?: Ref<HTMLInputElement>;
}) {
  const label = count > 0
    ? `${index + 1} / ${count}${count >= FIND_HIGHLIGHT_CAP ? "+" : ""}`
    : query.trim() ? "0 matches" : "";
  return (
    <div className="flex flex-wrap items-center gap-2">
      <input
        ref={inputRef}
        type="search"
        value={query}
        onChange={(e) => onQuery(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            onStep(e.shiftKey ? -1 : 1);
          }
        }}
        placeholder="Find in body"
        aria-label="Find in body"
        className="input-chrome px-2 py-0.5 text-xs text-slate-200 w-56"
      />
      <span className="text-[11px] text-slate-500" aria-live="polite">{label}</span>
      <button type="button" className="btn-ghost btn-sm" disabled={count === 0} onClick={() => onStep(-1)}>prev</button>
      <button type="button" className="btn-ghost btn-sm" disabled={count === 0} onClick={() => onStep(1)}>next</button>
    </div>
  );
}


function FindText({ body, fill }: { body: string; fill?: boolean }) {
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const [scrollTick, setScrollTick] = useState(0);
  const ranges = useMemo(() => findRanges(body, query), [body, query]);
  const active = wrapIndex(index, ranges.length);
  return (
    <div className={stack(fill)}>
      <div className="shrink-0">
        <FindBar
          query={query}
          onQuery={(q) => {
            setQuery(q);
            setIndex(0);
          }}
          count={ranges.length}
          index={Math.max(0, active)}
          onStep={(d) => {
            setIndex(active + d);
            setScrollTick((t) => t + 1);
          }}
        />
      </div>
      <div className={fill ? "flex-1 min-h-0" : undefined}>
        <HighlightedPre text={body} ranges={ranges} activeIndex={active} scrollTick={scrollTick} />
      </div>
    </div>
  );
}

function ChipTabs<T extends string>({ tabs, value, onChange }: {
  tabs: readonly (readonly [T, string])[];
  value: T;
  onChange: (t: T) => void;
}) {
  return (
    <div className="flex flex-wrap gap-1 text-xs shrink-0">
      {tabs.map(([id, label]) => (
        <button key={id} type="button" onClick={() => onChange(id)} className={value === id ? "chip chip-on" : "chip"}>
          {label}
        </button>
      ))}
    </div>
  );
}

function pathKey(parent: string, key: string | number): string {
  if (typeof key === "number") return `${parent}[${key}]`;
  if (!parent) return key;
  return /^[A-Za-z_][A-Za-z0-9_]*$/.test(key) ? `${parent}.${key}` : `${parent}[${JSON.stringify(key)}]`;
}

function leafPreview(value: unknown): ReactNode {
  if (typeof value === "string") return <span className="text-ok">{JSON.stringify(value)}</span>;
  if (typeof value === "number") return <span className="text-sky-300">{String(value)}</span>;
  if (typeof value === "boolean") return <span className="text-amber-300">{String(value)}</span>;
  if (value === null) return <span className="text-slate-500">null</span>;
  return <span className="text-slate-300">{String(value)}</span>;
}

function JsonNode({ value, path, name, depth, selectedPath, onSelect }: {
  value: unknown;
  path: string;
  name?: string | number;
  depth: number;
  selectedPath: string | null;
  onSelect: (path: string, value: unknown) => void;
}) {
  const isArr = Array.isArray(value);
  const expandable = value !== null && typeof value === "object";
  const [open, setOpen] = useState(depth < 2);
  const entries: [string | number, unknown][] = isArr
    ? value.map((v, i) => [i, v])
    : expandable
      ? Object.entries(value as Record<string, unknown>)
      : [];

  return (
    <div className="leading-5">
      <button
        type="button"
        onClick={() => {
          onSelect(path || "$", value);
          if (expandable) setOpen((o) => !o);
        }}
        className={`flex items-start gap-1 text-left w-full hover:bg-panel/70 rounded px-0.5 ${
          selectedPath === path ? "bg-panel" : ""
        }`}
      >
        <span className="text-slate-500 w-3 shrink-0 select-none">{expandable ? (open ? "▾" : "▸") : null}</span>
        {name != null && (
          <span className="text-slate-300 font-semibold shrink-0">
            {typeof name === "number" ? name : JSON.stringify(name)}
            <span className="text-slate-500">: </span>
          </span>
        )}
        {expandable ? (
          <span className="text-slate-500">
            {isArr ? (open ? "[" : `[${entries.length}]`) : open ? "{" : `{${entries.length}}`}
          </span>
        ) : (
          leafPreview(value)
        )}
      </button>
      {expandable && open && (
        <div className="ml-3 border-l border-border/60 pl-2">
          {entries.map(([k, v]) => (
            <JsonNode
              key={String(k)}
              value={v}
              path={pathKey(path, k)}
              name={k}
              depth={depth + 1}
              selectedPath={selectedPath}
              onSelect={onSelect}
            />
          ))}
          <div className="text-slate-500 pl-4">{isArr ? "]" : "}"}</div>
        </div>
      )}
    </div>
  );
}

export function JsonTreeViewer({ body, fill = false }: { body: string; fill?: boolean }) {
  const parsed = useMemo(() => {
    try {
      return { ok: true as const, value: JSON.parse(body) as unknown };
    } catch (e) {
      return { ok: false as const, error: String(e) };
    }
  }, [body]);
  const [selected, setSelected] = useState<{ path: string; value: unknown } | null>(null);
  const [copyMsg, setCopyMsg] = useState<string | null>(null);

  async function copy(text: string, label: string) {
    const result = await copyText(text);
    setCopyMsg(result.ok ? label : result.reason);
    window.setTimeout(() => setCopyMsg(null), 1500);
  }

  if (!parsed.ok) {
    return (
      <div className={stack(fill)}>
        <div className="text-xs text-bad shrink-0">{parsed.error}</div>
        <pre className={pre(fill)}>{body}</pre>
      </div>
    );
  }

  const applyPath = selected ? toJsonPath(selected.path) : "";
  return (
    <div className={stack(fill)}>
      <div className="flex flex-wrap items-center gap-2 text-xs shrink-0">
        <span className="text-slate-500 font-mono truncate max-w-[60%]">{selected ? applyPath : "(click a node)"}</span>
        {selected && (
          <>
            <button type="button" onClick={() => void copy(applyPath, "path copied")} className="btn-ghost btn-sm">
              copy path
            </button>
            <button
              type="button"
              onClick={() =>
                void copy(
                  typeof selected.value === "string" ? selected.value : JSON.stringify(selected.value, null, 2),
                  "value copied",
                )
              }
              className="btn-ghost btn-sm"
            >
              copy value
            </button>
          </>
        )}
        {copyMsg && <span className="text-ok">{copyMsg}</span>}
      </div>
      <div className={`${fill ? "flex-1 min-h-0" : "max-h-80"} overflow-auto text-xs font-mono text-slate-200`}>
        <JsonNode
          value={parsed.value}
          path=""
          depth={0}
          selectedPath={selected?.path ?? null}
          onSelect={(path, value) => setSelected({ path, value })}
        />
      </div>
    </div>
  );
}


function HtmlPreview({ body, baseUrl, fill = false }: { body: string; baseUrl?: string | null; fill?: boolean }) {
  const srcDoc = useMemo(() => buildHtmlSrcDoc(body, baseUrl), [body, baseUrl]);
  const fullDoc = isFullDocument(body);
  const wrapRef = useRef<HTMLDivElement>(null);
  const [scale, setScale] = useState(1);
  const scaled = !fill && fullDoc;

  useEffect(() => {
    const el = wrapRef.current;
    if (!scaled || !el) return setScale(1);
    const update = () => setScale(Math.min(1, (el.clientWidth || PREVIEW_LAYOUT_WIDTH) / PREVIEW_LAYOUT_WIDTH));
    update();
    const ro = new ResizeObserver(update);
    ro.observe(el);
    return () => ro.disconnect();
  }, [scaled, srcDoc]);

  return (
    <div
      ref={wrapRef}
      className={`${fill ? "relative h-full min-h-0 " : ""}w-full overflow-hidden bg-white border border-border rounded`}
      style={scaled ? { height: Math.max(200, Math.round(480 * scale)) } : undefined}
    >
      <iframe
        title="HTML response preview"
        sandbox=""
        srcDoc={srcDoc}
        className={
          fill
            ? "absolute inset-0 w-full h-full bg-white border-0"
            : fullDoc
              ? "bg-white border-0 origin-top-left"
              : "w-full h-80 bg-white"
        }
        style={scaled ? { width: PREVIEW_LAYOUT_WIDTH, height: 1080, transform: `scale(${scale})` } : undefined}
      />
    </div>
  );
}

function chunkLabel(chunk: FlightChunk): string {
  const size = chunk.size >= 1024 ? `${(chunk.size / 1024).toFixed(1)}kb` : `${chunk.size}b`;
  if (chunk.kind === "html") return `#${chunk.id} · html · ${size}`;
  if (chunk.kind !== "data") return `#${chunk.id} · ${size}`;
  const v = chunk.value;
  const hint = Array.isArray(v)
    ? `array[${v.length}]`
    : v !== null && typeof v === "object"
      ? `object{${Object.keys(v as object).length}}`
      : typeof v;
  return `#${chunk.id} · ${hint} · ${size}`;
}

function ChunkTab({ chunks, empty, fill, render }: {
  chunks: FlightChunk[];
  empty: string;
  fill?: boolean;
  render: (chunk: FlightChunk) => ReactNode;
}) {
  const [idx, setIdx] = useState(0);
  useEffect(() => setIdx(0), [chunks]);
  const chunk = chunks[idx] ?? chunks[0];
  return (
    <div className={fill ? "flex-1 min-h-0 flex flex-col gap-2" : "space-y-2"}>
      {chunks.length === 0 ? (
        <div className="text-xs text-slate-500">{empty}</div>
      ) : (
        <>
          <select
            value={String(idx)}
            onChange={(e) => setIdx(Number(e.target.value))}
            className="input-chrome px-2 py-1 text-xs text-slate-200 max-w-full shrink-0"
          >
            {chunks.map((c, i) => (
              <option key={`${c.id}-${i}`} value={i}>{chunkLabel(c)}</option>
            ))}
          </select>
          {chunk && render(chunk)}
        </>
      )}
    </div>
  );
}

function FlightViewer({ body, baseUrl, fill = false }: { body: string; baseUrl?: string | null; fill?: boolean }) {
  const chunks = useMemo(() => parseFlightBody(body), [body]);
  const dataChunks = useMemo(() => flightDataChunks(chunks), [chunks]);
  const htmlChunks = useMemo(() => flightHtmlChunks(chunks), [chunks]);
  const defaultTab = dataChunks.length > 0 ? "data" : htmlChunks.length > 0 ? "html" : "raw";
  const [tab, setTab] = useState<"data" | "html" | "raw">(defaultTab);
  useEffect(() => setTab(defaultTab), [body, defaultTab]);
  const box = fill ? "flex-1 min-h-0" : undefined;

  return (
    <div className={stack(fill)}>
      <ChipTabs
        tabs={[["data", `Data (${dataChunks.length})`], ["html", `HTML (${htmlChunks.length})`], ["raw", "Raw"]] as const}
        value={tab}
        onChange={setTab}
      />
      {tab === "data" && (
        <ChunkTab
          chunks={dataChunks}
          empty="No JSON data chunks"
          fill={fill}
          render={(c) => (
            <div className={box}>
              <JsonTreeViewer body={JSON.stringify(c.value, null, 2)} fill={fill} />
            </div>
          )}
        />
      )}
      {tab === "html" && (
        <ChunkTab
          chunks={htmlChunks}
          empty="No HTML chunks"
          fill={fill}
          render={(c) =>
            typeof c.value === "string" && (
              <div className={box}>
                <HtmlPreview body={c.value} baseUrl={baseUrl} fill={fill} />
              </div>
            )
          }
        />
      )}
      {tab === "raw" && <pre className={pre(fill)}>{body}</pre>}
    </div>
  );
}

function HtmlPageOrRaw({ body, baseUrl, fill }: { body: string; baseUrl?: string | null; fill?: boolean }) {
  const [tab, setTab] = useState<"page" | "raw">("page");
  return (
    <div className={stack(fill)}>
      <ChipTabs tabs={[["page", "Page"], ["raw", "Raw"]] as const} value={tab} onChange={setTab} />
      <div className={fill ? "flex-1 min-h-0 min-w-0" : undefined}>
        {tab === "page" ? <HtmlPreview body={body} baseUrl={baseUrl} fill={fill} /> : <FindText body={body} fill={fill} />}
      </div>
    </div>
  );
}

export default function ResponseBodyViewer({ body, contentType, baseUrl, fill = false }: {
  body: string;
  contentType?: string | null;
  baseUrl?: string | null;
  fill?: boolean;
}) {
  const kind = useMemo(() => detectBodyKind(body || "", contentType), [body, contentType]);
  if (!body) return <pre className="overflow-auto max-h-64 text-xs text-slate-300">(empty body)</pre>;
  if (kind === "json") return <JsonTreeViewer body={body} fill={fill} />;
  if (kind === "flight") return <FlightViewer body={body} baseUrl={baseUrl} fill={fill} />;
  if (kind === "html") {
    return (
      <div className={fill ? "h-full min-h-0" : undefined}>
        <HtmlPageOrRaw body={body} baseUrl={baseUrl} fill={fill} />
      </div>
    );
  }
  return <FindText body={body} fill={fill} />;
}
