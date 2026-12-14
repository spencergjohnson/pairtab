export type NetworkTextSide = "all" | "request" | "response";
export type NetworkTextIn = "all" | "headers" | "body" | "cookies";
export type NetworkUrlIn = "all" | "request" | "page";

type Option<T> = { key: T; label: string };

export const NETWORK_TEXT_SIDES: Option<NetworkTextSide>[] = [
  { key: "all", label: "All" },
  { key: "request", label: "Request" },
  { key: "response", label: "Response" },
];

export const NETWORK_TEXT_INS: Option<NetworkTextIn>[] = [
  { key: "all", label: "All" },
  { key: "headers", label: "Headers" },
  { key: "body", label: "Body" },
  { key: "cookies", label: "Cookies" },
];

export const NETWORK_URL_INS: Option<NetworkUrlIn>[] = [
  { key: "all", label: "Both" },
  { key: "request", label: "Request URL" },
  { key: "page", label: "Browser URL" },
];


const HITS: Record<string, [label: string, tab: SearchHitTab]> = {
  "set-cookie": ["Set-Cookie", "cookies"],
  cookie: ["Cookie", "cookies"],
  response_headers: ["Response headers", "headers"],
  request_headers: ["Request headers", "headers"],
  query: ["Query", "params"],
  response_body: ["Response body", "response"],
  request_body: ["Request body", "request"],
  url: ["URL", "headers"],
  page_url: ["Tab URL", "headers"],
};
const HIT_ORDER = Object.keys(HITS);

export type SearchHitTab = "headers" | "cookies" | "params" | "request" | "response";

const JUNK_PAGE_PREFIXES = ["about:", "chrome:", "chrome-error:", "chrome-extension:", "data:", "blob:"];

export function hitLabel(hit: string): string {
  return HITS[hit]?.[0] || hit;
}

export function sortHits(hits: string[]): string[] {
  const rank = (h: string) => (HIT_ORDER.includes(h) ? HIT_ORDER.indexOf(h) : 99);
  return [...hits].sort((a, b) => rank(a) - rank(b));
}

export function tabFromHits(hits: string[] | null | undefined): SearchHitTab {
  return HITS[sortHits(hits || [])[0]]?.[1] || "response";
}

export function rowTextMatches(
  hay: string | null | undefined,
  needle: string,
): boolean {
  if (!needle || hay == null) return false;
  return hay.toLowerCase().includes(needle.toLowerCase());
}

export function headerRowHighlighted(
  row: { name: string; value: string },
  needle: string,
  mode: "headers" | "cookies",
): boolean {
  if (!needle) return false;
  const n = needle.toLowerCase();
  const name = row.name.toLowerCase();
  const isCookie = name === "cookie" || name === "set-cookie";
  if (mode === "cookies") {
    return isCookie && row.value.toLowerCase().includes(n);
  }
  return name.includes(n) || row.value.toLowerCase().includes(n);
}

function pageUrlHay(row: { page_url?: string | null }): string | null {
  const page = (row.page_url || "").trim();
  const lower = page.toLowerCase();
  return page && !JUNK_PAGE_PREFIXES.some((p) => lower.startsWith(p)) ? page : null;
}

export function urlOrPageContains(
  row: { url?: string | null; page_url?: string | null },
  needle: string,
  urlIn: NetworkUrlIn = "all",
): boolean {
  if (!needle) return true;
  const n = needle.toLowerCase();
  const urlHit = urlIn !== "page" && (row.url || "").toLowerCase().includes(n);
  const pageHit = urlIn !== "request" && !!pageUrlHay(row)?.toLowerCase().includes(n);
  return urlHit || pageHit;
}


export function urlFilterPageReason(
  row: { url?: string | null; page_url?: string | null },
  needle: string,
  urlIn: NetworkUrlIn = "all",
): string | null {
  if (!needle.trim() || urlIn === "request") return null;
  const page = pageUrlHay(row);
  const n = needle.toLowerCase();
  if (!page || !page.toLowerCase().includes(n)) return null;
  return urlIn === "all" && (row.url || "").toLowerCase().includes(n) ? null : page;
}

export function searchFiltersAreDefault(
  side: NetworkTextSide,
  textIn: NetworkTextIn,
  urlContains: string,
  typeFilter: string,
  urlIn: NetworkUrlIn = "all",
): boolean {
  return side === "all" && textIn === "all" && !urlContains.trim() && typeFilter === "all" && urlIn === "all";
}
