import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  isHtmlNetworkRow,
  type NetworkExport,
  type NetworkRequestDetail,
  type NetworkRequestSummary,
} from "../../api";
import { copyText } from "../../copyText";
import ResponseBodyViewer from "./ResponseBodyViewer";
import CapturePreview, { type CapturePreviewProps } from "./CapturePreview";
import { shortUrl } from "./shortUrl";
import { NETWORK_TYPE_FILTERS, type NetworkTypeFilter } from "./typeFilters";
import {
  NETWORK_TEXT_INS,
  NETWORK_TEXT_SIDES,
  NETWORK_URL_INS,
  headerRowHighlighted,
  hitLabel,
  rowTextMatches,
  searchFiltersAreDefault,
  urlFilterPageReason,
  urlOrPageContains,
  type NetworkTextIn,
  type NetworkTextSide,
  type NetworkUrlIn,
} from "./searchFilters";
import {
  fieldValuePreview,
  formatFieldLines,
  formatHeaderLines,
  formatQueryString,
  headerRows,
  headerValue,
  looksLikeJsonValue,
  mergeCookieFromExportHeaders,
  parseQueryParams,
  parseRequestFields,
  parseUrlParts,
  type NameValue,
  type RequestField,
} from "./requestParts";
import {
  asCookieHeader,
  cookieDiffRows,
  extraChangedCount,
  type CookieDiffRow,
  type CookieSnap,
} from "./cookieJar";
import { bodyCaptureFlag } from "./bodyCaptureFlag";
import { isPageRow } from "./pages";
import { prettyJsonOrRaw } from "./textFind";

const DETAIL_TABS = {
  headers: "URL, request headers, response headers",
  cookies: "sent with the request vs the session at the end",
  params: "Query string and form fields (urlencoded / multipart)",
  request: "Request body / payload",
  response: undefined,
  json: "Request template (method, URL, headers, body, cookies)",
};

export type NetExportTab = keyof typeof DETAIL_TABS;

type Props = {
  rows: NetworkRequestSummary[];
  selectedId: string | null;
  onSelectRow: (row: NetworkRequestSummary) => void;
  textFilter: string;
  onTextFilterChange: (v: string) => void;
  onTextFilterSubmit?: () => void;
  textSide: NetworkTextSide;
  onTextSideChange: (v: NetworkTextSide) => void;
  textIn: NetworkTextIn;
  onTextInChange: (v: NetworkTextIn) => void;
  urlContains: string;
  onUrlContainsChange: (v: string) => void;
  onUrlContainsSubmit?: () => void;
  matchInById?: Record<string, string[]>;
  onClearSearchFilters?: () => void;
  typeFilter: NetworkTypeFilter;
  onTypeFilterChange: (t: NetworkTypeFilter) => void;
  typeFiltersDisabled?: boolean;
  emptyMessage: string;
  toolbarEnd?: ReactNode;
  aboveTable?: ReactNode;
  timeSort?: "asc" | "desc";
  onToggleTimeSort?: () => void;
  netDetail: NetworkRequestDetail | null;
  netExport: NetworkExport | null;
  netTab: NetExportTab;
  onNetTabChange: (t: NetExportTab) => void;

  onCopyExport: () => void;
  copyMessage?: string | null;
  exportActions?: ReactNode;
  capture: CapturePreviewProps;

  layout?: "stack" | "preview";
  snippetClassName?: string;

  sessionCookies?: CookieSnap[] | null;
};

const lc = (v: string | null | undefined) => (v || "").toLowerCase();
const PANE = "border border-border rounded p-3 bg-bg";

function Empty({ children }: { children: ReactNode }) {
  return <div className="text-xs text-slate-500 py-2">{children}</div>;
}

function CopyValue({ value, className = "w-full", children }: {
  value: string;
  className?: string;
  children?: ReactNode;
}) {
  return (
    <button
      type="button"
      className={`text-left hover:text-accent ${className}`}
      title="Copy value"
      onClick={() => void copyText(value)}
    >
      {children ?? (value || "—")}
    </button>
  );
}

function Section({ title, className = "mb-3", children }: {
  title: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={className}>
      <div className="text-xs text-slate-400 mb-1 px-1">{title}</div>
      {children}
    </div>
  );
}

function FilterSelect<T extends string>({ label, value, options, onChange, title }: {
  label: string;
  value: T;
  options: { key: T; label: string }[];
  onChange: (v: T) => void;
  title?: string;
}) {
  return (
    <label className="flex items-center gap-1 text-xs text-slate-400">
      {label}
      <select
        value={value}
        onChange={(e) => onChange(e.target.value as T)}
        className={`input-chrome px-2 py-1 text-xs ${
          value !== "all" ? "border-accent/70 bg-accent/15 text-accent" : "text-slate-200"
        }`}
        title={title}
      >
        {options.map(({ key, label }) => (
          <option key={key} value={key}>{label}</option>
        ))}
      </select>
    </label>
  );
}

function CookieDiffTable({ rows, needle }: { rows: CookieDiffRow[]; needle: string }) {
  if (rows.length === 0) return <Empty>No cookies captured for this request.</Empty>;
  const n = needle.toLowerCase();
  const cell = "px-2 py-1 font-mono text-slate-200 break-all";
  return (
    <table className="w-full text-xs text-left">
      <thead className="text-slate-500">
        <tr>
          <th className="px-2 py-1 font-normal">name</th>
          <th className="px-2 py-1 font-normal">sent</th>
          <th className="px-2 py-1 font-normal">session end</th>
          <th className="px-2 py-1 font-normal hidden lg:table-cell">domain</th>
          <th className="px-2 py-1 font-normal"> </th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => {
          const lit = Boolean(n) &&
            [row.name, row.extraValue, row.endValue, row.domain].some((v) => lc(v).includes(n));
          return (
            <tr key={row.name} className={`border-t border-border/40 ${lit ? "bg-accent/15" : ""}`}>
              <td className="px-2 py-1 font-mono text-slate-300 whitespace-nowrap">{row.name}</td>
              <td className={cell}>{row.extraValue ?? "—"}</td>
              <td className={cell}>{row.endValue ?? "—"}</td>
              <td className="px-2 py-1 font-mono text-slate-500 hidden lg:table-cell">{row.domain || "—"}</td>
              <td className="px-2 py-1 text-slate-500 whitespace-nowrap">{row.badges.join(" ") || "—"}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function formatWallTime(wallTime?: number | null): string {
  if (wallTime == null || !Number.isFinite(wallTime)) return "—";
  const d = new Date(wallTime * 1000);
  if (Number.isNaN(d.getTime())) return "—";
  return `${d.toTimeString().slice(0, 8)}.${String(d.getMilliseconds()).padStart(3, "0")}`;
}

function statusText(row: { status?: number | null; error_text?: string | null } | null): string {
  if (row?.status != null) return String(row.status);
  if (row?.error_text) return "fail";
  return "—";
}

function KeyValueTable({ rows, emptyMessage, needle = "", mode = "headers" }: {
  rows: NameValue[];
  emptyMessage: string;
  needle?: string;
  mode?: "headers" | "cookies" | "any";
}) {
  if (rows.length === 0) return <Empty>{emptyMessage}</Empty>;
  return (
    <table className="w-full text-xs text-left">
      <tbody>
        {rows.map((row, i) => {
          const lit = Boolean(needle) &&
            (mode === "any"
              ? rowTextMatches(row.name, needle) || rowTextMatches(row.value, needle)
              : headerRowHighlighted(row, needle, mode));
          return (
            <tr key={`${row.name}-${i}`} className={`border-t border-border/40 ${lit ? "bg-accent/15" : ""}`}>
              <td className={`px-2 py-1 align-top whitespace-nowrap font-mono w-[30%] ${lit ? "text-accent" : "text-slate-400"}`}>
                {row.name}
              </td>
              <td className="px-2 py-1 text-slate-200 align-top font-mono break-all">
                <CopyValue value={row.value} />
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}


function FieldTable({ fields }: { fields: RequestField[] }) {
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  if (fields.length === 0) return <Empty>No form fields.</Empty>;
  return (
    <table className="w-full text-xs text-left">
      <tbody>
        {fields.map((field, i) => {
          const key = `${field.name}-${i}`;
          const isJson = Boolean(field.json || looksLikeJsonValue(field.value));
          const open = Boolean(expanded[key]);
          let cell: ReactNode;
          if (field.filename) {
            cell = <span className="text-slate-400">[file: {field.filename}]</span>;
          } else if (isJson || (field.value || "").length > 120) {
            cell = (
              <div>
                <div className="flex flex-wrap items-start gap-2">
                  <CopyValue value={field.value} className="flex-1">
                    {open ? (isJson ? prettyJsonOrRaw(field.value) : field.value) : fieldValuePreview(field.value)}
                  </CopyValue>
                  <button
                    type="button"
                    className="shrink-0 text-slate-400 hover:text-slate-200"
                    onClick={() => setExpanded((prev) => ({ ...prev, [key]: !open }))}
                  >
                    {open ? "collapse" : "expand"}
                  </button>
                </div>
                {open && isJson && (
                  <div className="mt-1 max-h-48 overflow-auto border border-border/40 rounded bg-bg/50 p-1">
                    <ResponseBodyViewer body={field.value} contentType="application/json" />
                  </div>
                )}
              </div>
            );
          } else {
            cell = <CopyValue value={field.value} />;
          }
          return (
            <tr key={key} className="border-t border-border/40">
              <td className="px-2 py-1 text-slate-400 align-top whitespace-nowrap font-mono w-[30%]">{field.name}</td>
              <td className="px-2 py-1 text-slate-200 align-top font-mono break-all">{cell}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function generalRows(d: {
  url: string; pageUrl: string; method: string; status: string; resourceType: string; mimeType: string;
}): NameValue[] {
  const parts = parseUrlParts(d.url);
  const opt: [string, string][] = [
    ["Request URL", d.url || "—"],
    ["Page URL", d.pageUrl && d.pageUrl !== d.url ? d.pageUrl : ""],
    ["Request Method", d.method || "—"],
    ["Status Code", d.status || "—"],
    ["Scheme", parts.scheme],
    ["Host", parts.host],
    ["Path", parts.path],
    ["Query String", parts.query],
    ["Resource Type", d.resourceType],
    ["MIME Type", d.mimeType],
  ];
  return opt.filter(([, v]) => v).map(([name, value]) => ({ name, value }));
}

function BodyFlag({ row }: { row: NetworkRequestSummary }) {
  const flag = bodyCaptureFlag(row);
  return (
    <td className="px-2 py-1 text-center hidden lg:table-cell" title={flag.title}>
      {flag.kind === "ok" ? (
        <span className="text-ok">●</span>
      ) : (
        <span className="text-slate-600">—</span>
      )}
    </td>
  );
}

export default function NetworkRequestInspector({
  rows,
  selectedId,
  onSelectRow,
  textFilter,
  onTextFilterChange,
  onTextFilterSubmit,
  textSide,
  onTextSideChange,
  textIn,
  onTextInChange,
  urlContains,
  onUrlContainsChange,
  onUrlContainsSubmit,
  matchInById,
  onClearSearchFilters,
  typeFilter,
  onTypeFilterChange,
  typeFiltersDisabled,
  emptyMessage,
  toolbarEnd,
  aboveTable,
  timeSort = "desc",
  onToggleTimeSort,
  netDetail,
  netExport,
  netTab,
  onNetTabChange,
  onCopyExport,
  copyMessage,
  exportActions,
  capture,
  layout = "stack",
  snippetClassName = "border border-border rounded p-3 bg-bg max-h-96 overflow-auto text-xs text-slate-300 whitespace-pre-wrap",
  sessionCookies = null,
}: Props) {
  const hasSelection = !!(selectedId || netExport || netDetail);
  const preview = layout === "preview";
  const [localCopyMsg, setLocalCopyMsg] = useState<string | null>(null);
  const [urlIn, setUrlIn] = useState<NetworkUrlIn>("all");
  const [requestRawOpen, setRequestRawOpen] = useState(false);
  const urlNeedle = urlContains.trim();
  const searchNeedle = textFilter.trim();
  const displayRows = useMemo(
    () => (urlNeedle ? rows.filter((row) => urlOrPageContains(row, urlNeedle, urlIn)) : rows),
    [rows, urlNeedle, urlIn],
  );
  useEffect(() => setLocalCopyMsg(null), [selectedId]);
  useEffect(() => setRequestRawOpen(false), [selectedId, netDetail?.post_data]);

  const pageUrl =
    netExport?.page_url ||
    netDetail?.page_url ||
    (typeof netExport?.template?.page_url === "string" ? netExport.template.page_url : "");
  const requestUrl = netExport?.url ?? netDetail?.url ?? "";
  const postData = netDetail?.post_data || "";
  const contentType = headerValue(netDetail?.headers, "content-type");

  const reqHeaderRows = useMemo(
    () => headerRows(mergeCookieFromExportHeaders(netDetail?.headers, netExport?.template ?? null)),
    [netDetail?.headers, netExport?.template],
  );
  const respHeaderRows = useMemo(() => headerRows(netDetail?.response_headers), [netDetail?.response_headers]);
  const setCookieRows = respHeaderRows.filter((r) => r.name.toLowerCase() === "set-cookie");
  const queryRows = useMemo(() => parseQueryParams(requestUrl), [requestUrl]);
  const parsedFields = useMemo(
    () => parseRequestFields(netDetail?.post_data, contentType),
    [netDetail?.post_data, contentType],
  );
  const formFields = parsedFields.fields;
  const cookieDiff = useMemo(
    () => cookieDiffRows(netDetail?.cookies_sent, sessionCookies),
    [netDetail?.cookies_sent, sessionCookies],
  );
  const extraChanged = extraChangedCount(cookieDiff);

  function tabCopyText(): string {
    const parts: string[] = [];
    if (netTab === "headers") {
      if (requestUrl) parts.push(`Request URL: ${requestUrl}`);
      if (reqHeaderRows.length) parts.push("Request Headers:", formatHeaderLines(reqHeaderRows));
      if (respHeaderRows.length) parts.push("Response Headers:", formatHeaderLines(respHeaderRows));
    } else if (netTab === "params") {
      if (queryRows.length) parts.push(formatQueryString(queryRows));
      if (formFields.length) {
        if (parts.length) parts.push("");
        parts.push(parsedFields.kind === "multipart" ? formatFieldLines(formFields) : formatQueryString(formFields));
      }
    } else if (netTab === "cookies") {
      const sent = asCookieHeader(netDetail?.cookies_sent ?? []);
      if (sent) parts.push(sent);
      if (setCookieRows.length) {
        if (parts.length) parts.push("");
        parts.push("Set-Cookie:", formatHeaderLines(setCookieRows));
      }
    } else if (netTab === "request") {
      parts.push(postData);
    }
    return parts.join("\n");
  }
  const copyDisabled = netTab === "response" || (netTab === "json" ? !netExport : !tabCopyText());

  async function handleCopy() {
    setLocalCopyMsg(null);
    if (netTab === "json") return onCopyExport();
    const text = tabCopyText();
    if (!text) return setLocalCopyMsg("nothing to copy");
    const result = await copyText(text);
    setLocalCopyMsg(result.ok ? `copied ${netTab}` : result.reason);
  }

  const shownCopyMsg = localCopyMsg || copyMessage;
  const filtersDefault = searchFiltersAreDefault(textSide, textIn, urlContains, typeFilter, urlIn);
  const urlInTitle =
    urlIn === "request"
      ? "Only rows whose request URL contains this string"
      : urlIn === "page"
        ? "Only rows whose browser URL contains this string"
        : "Only rows whose request URL or browser URL contain this string";
  const highlightMode = textIn === "cookies" ? "cookies" : "headers";

  function renderDetailPane(): ReactNode {
    if (netTab === "headers") {
      const general = generalRows({
        url: requestUrl,
        pageUrl,
        method: netExport?.method ?? netDetail?.method ?? "",
        status: statusText(netDetail),
        resourceType: netDetail?.resource_type || "",
        mimeType: netDetail?.mime_type || "",
      });
      return (
        <div className={`${PANE} max-h-96 overflow-auto`}>
          <Section title="General"><KeyValueTable rows={general} emptyMessage="—" /></Section>
          <Section title="Request Headers">
            <KeyValueTable rows={reqHeaderRows} emptyMessage="No request headers stored." needle={searchNeedle} mode={highlightMode} />
          </Section>
          <Section title="Response Headers" className="">
            <KeyValueTable rows={respHeaderRows} emptyMessage="No response headers stored." needle={searchNeedle} mode={highlightMode} />
          </Section>
        </div>
      );
    }

    if (netTab === "cookies") {
      return (
        <div className={`${PANE} max-h-96 overflow-auto`}>
          {extraChanged > 0 ? (
            <div className="text-xs text-amber-300 mb-2 px-1">
              {extraChanged} cookie{extraChanged === 1 ? "" : "s"} changed since this request
            </div>
          ) : null}
          {!Array.isArray(netDetail?.cookies_sent) ? (
            <div className="text-xs text-slate-500 mb-2 px-1">This request sent no cookies</div>
          ) : null}
          <CookieDiffTable rows={cookieDiff} needle={searchNeedle} />
          <Section title="Set-Cookie" className="mt-3">
            <KeyValueTable rows={setCookieRows} emptyMessage="No Set-Cookie on this response." needle={searchNeedle} mode="cookies" />
          </Section>
        </div>
      );
    }

    if (netTab === "params") {
      const ct = lc(contentType);
      const showForm = formFields.length > 0 || parsedFields.kind !== "none" ||
        (postData && (ct.includes("application/x-www-form-urlencoded") || ct.includes("multipart/form-data")));
      return (
        <div className={`${PANE} max-h-96 overflow-auto`}>
          <Section title="Query String Parameters">
            <KeyValueTable rows={queryRows} emptyMessage="No query string parameters." needle={searchNeedle} mode="any" />
          </Section>
          {showForm ? (
            <Section title={parsedFields.kind === "multipart" ? "Form Data (multipart)" : "Form Data"} className="">
              <FieldTable fields={formFields} />
            </Section>
          ) : null}
        </div>
      );
    }

    if (netTab === "request") {
      return (
        <div className={PANE}>
          {formFields.length > 0 ? (
            <div className="space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <div className="text-xs text-slate-400 px-1">
                  {parsedFields.kind === "multipart" ? "Multipart fields" : "Form fields"}
                </div>
                <button
                  type="button"
                  className="text-xs text-slate-400 hover:text-slate-200"
                  onClick={() => setRequestRawOpen((o) => !o)}
                >
                  {requestRawOpen ? "Hide raw" : "Raw"}
                </button>
              </div>
              <FieldTable fields={formFields} />
              {requestRawOpen && (
                <pre className="mt-2 overflow-auto max-h-64 text-xs text-slate-400 whitespace-pre-wrap border border-border/40 rounded p-2">
                  {postData}
                </pre>
              )}
            </div>
          ) : (
            <>
              <ResponseBodyViewer body={postData} contentType={contentType} baseUrl={requestUrl || undefined} />
              {!postData && <div className="text-xs text-slate-500 mt-2">No request body stored.</div>}
            </>
          )}
        </div>
      );
    }

    if (netTab === "response") {
      return (
        <div className={preview ? "flex-1 min-h-0 flex flex-col gap-3" : "space-y-3"}>
          <div className={preview ? "flex-1 min-h-[16rem]" : undefined}>
            <CapturePreview {...capture} fill={preview} />
          </div>
        </div>
      );
    }

    return (
      <pre className={snippetClassName}>
        {netExport ? JSON.stringify(netExport.template, null, 2) : "—"}
      </pre>
    );
  }

  return (
    <div className={preview ? "h-full min-h-0 flex flex-col gap-3" : "space-y-3"}>
      <div className="space-y-2">
        <div className="flex flex-wrap gap-2 items-center">
          <input
            type="search"
            value={textFilter}
            onChange={(e) => onTextFilterChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") onTextFilterSubmit?.();
            }}
            placeholder="Find in request/response"
            className="input-chrome px-2 py-1 text-xs text-slate-200 w-72"
            title="Find text in the selected request/response fields"
          />
          <div className="flex flex-wrap gap-1 items-center">
            {NETWORK_TYPE_FILTERS.map(({ key, label, title }) => (
              <button
                key={key}
                type="button"
                onClick={() => onTypeFilterChange(key)}
                disabled={typeFiltersDisabled}
                title={title}
                className={typeFilter === key ? "chip chip-on" : "chip"}
              >
                {label}
              </button>
            ))}
          </div>
          {toolbarEnd}
          <span className="text-xs text-slate-500">{displayRows.length} shown</span>
        </div>
        <div className="flex flex-wrap gap-2 items-center">
          <FilterSelect label="In" value={textSide} options={NETWORK_TEXT_SIDES} onChange={onTextSideChange} />
          <FilterSelect label="Look in" value={textIn} options={NETWORK_TEXT_INS} onChange={onTextInChange} />
          <FilterSelect label="URL" value={urlIn} options={NETWORK_URL_INS} onChange={setUrlIn} title={urlInTitle} />
          <input
            type="search"
            value={urlContains}
            onChange={(e) => onUrlContainsChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") (onUrlContainsSubmit ?? onTextFilterSubmit)?.();
            }}
            placeholder="URL contains (optional)"
            className={`input-chrome px-2 py-1 text-xs w-56 ${
              urlNeedle ? "border-accent/70 bg-accent/15 text-accent" : "text-slate-200"
            }`}
            title={urlInTitle}
          />
          {!filtersDefault && onClearSearchFilters ? (
            <button
              type="button"
              onClick={() => {
                setUrlIn("all");
                onClearSearchFilters();
              }}
              className="btn-ghost btn-sm"
            >
              Clear
            </button>
          ) : null}
        </div>
        {!searchNeedle && (textSide !== "all" || textIn !== "all") ? (
          <div className="text-xs text-slate-500">Look in applies when you search</div>
        ) : null}
      </div>

      {aboveTable}

      <div className={preview ? "flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-2 gap-3" : "contents"}>
        <div className={`overflow-auto border border-border rounded ${preview ? "flex-1 min-h-0" : "max-h-72"}`}>
          <table className="w-full text-xs text-left">
            <thead className="bg-panel text-slate-400 sticky top-0">
              <tr>
                <th className="px-2 py-1 hidden lg:table-cell">
                  <button
                    type="button"
                    className="hover:text-slate-200"
                    onClick={onToggleTimeSort}
                    title="Sort by request time"
                  >
                    time {timeSort === "desc" ? "▾" : "▴"}
                  </button>
                </th>
                <th className="px-2 py-1">method</th>
                <th className="px-2 py-1">status</th>
                <th className="px-2 py-1 hidden lg:table-cell">type</th>
                <th className="px-2 py-1 hidden lg:table-cell" title="Response body captured for search">body</th>
                <th className="px-2 py-1">url</th>
              </tr>
            </thead>
            <tbody>
              {displayRows.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-3 py-4 text-slate-500 text-center">{emptyMessage}</td>
                </tr>
              ) : (
                displayRows.map((row) => {
                  const htmlRow = isHtmlNetworkRow(row);
                  const pageReason = urlFilterPageReason(row, urlNeedle, urlIn);
                  const page = isPageRow(row);
                  return (
                    <tr
                      key={row.request_id}
                      onClick={() => onSelectRow(row)}
                      className={`border-t border-border/50 cursor-pointer ${
                        row.request_id === selectedId ? "bg-panel" : "hover:bg-panel/80"
                      }`}
                    >
                      <td
                        className="px-2 py-1 text-slate-400 font-mono whitespace-nowrap hidden lg:table-cell"
                        title={row.wall_time != null ? new Date(row.wall_time * 1000).toISOString() : undefined}
                      >
                        {formatWallTime(row.wall_time)}
                      </td>
                      <td className="px-2 py-1 text-accent">{row.method}</td>
                      <td
                        className="px-2 py-1"
                        title={
                          row.error_text || undefined
                        }
                      >
                        {statusText(row)}
                      </td>
                      <td
                        className={`px-2 py-1 hidden lg:table-cell ${htmlRow ? "text-accent" : "text-slate-400"}`}
                        title={page ? "Page load (screenshots)" : row.mime_type || undefined}
                      >
                        {page ? "page" : (row.resource_type ?? "—")}
                      </td>
                      <BodyFlag row={row} />
                      <td
                        className={`px-2 py-1 ${htmlRow ? "text-accent" : "text-slate-300"}`}
                        title={pageReason ? `${row.url}\n${pageReason}` : row.url}
                      >
                        <span className="inline-flex items-center gap-1 max-w-full flex-wrap">
                          <span className="truncate">{shortUrl(row.url)}</span>
                          {(matchInById?.[row.request_id] || row.match_in || []).map((hit) => (
                            <span key={hit} className="chip chip-on shrink-0 text-[10px] !py-px !px-1">
                              {hitLabel(hit)}
                            </span>
                          ))}
                        </span>
                        {pageReason ? (
                          <div className="text-[10px] text-slate-500 truncate" title={pageReason}>
                            {shortUrl(pageReason)}
                          </div>
                        ) : null}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        <div className={preview ? "min-h-[16rem] min-w-0 flex flex-col gap-2 overflow-hidden" : "contents"}>
          {hasSelection ? (
            <div className={preview ? "flex-1 min-h-0 flex flex-col" : undefined}>
              <div className="flex flex-wrap gap-2 mb-2 items-center shrink-0">
                {(Object.keys(DETAIL_TABS) as NetExportTab[]).map((t) => (
                  <button
                    key={t}
                    type="button"
                    onClick={() => {
                      setLocalCopyMsg(null);
                      onNetTabChange(t);
                    }}
                    className={netTab === t ? "chip chip-on" : "chip"}
                    title={DETAIL_TABS[t]}
                  >
                    {t}
                  </button>
                ))}
                {netTab !== "response" ? (
                  <button
                    type="button"
                    onClick={() => void handleCopy()}
                    disabled={copyDisabled}
                    className="btn-ok btn-sm"
                  >
                    copy {netTab}
                  </button>
                ) : null}
                {exportActions}
                {shownCopyMsg && <span className="text-xs text-ok">{shownCopyMsg}</span>}
              </div>

              <div className={preview ? "flex-1 min-h-[16rem] min-w-0" : undefined}>{renderDetailPane()}</div>
            </div>
          ) : preview ? (
            <p className="text-xs text-slate-500">Select a request to inspect the response.</p>
          ) : null}
        </div>
      </div>
    </div>
  );
}
