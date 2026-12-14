export const FIND_HIGHLIGHT_CAP = 200;

export type FindRange = { start: number; end: number };

export function findRanges(haystack: string, needle: string, cap = FIND_HIGHLIGHT_CAP): FindRange[] {
  const n = needle.trim().toLowerCase();
  if (!n) return [];
  const lower = (haystack || "").toLowerCase();
  const out: FindRange[] = [];
  for (let at = lower.indexOf(n); at >= 0 && out.length < cap; at = lower.indexOf(n, at + n.length)) {
    out.push({ start: at, end: at + n.length });
  }
  return out;
}

export function wrapIndex(index: number, count: number): number {
  if (count <= 0) return -1;
  const n = index % count;
  return n < 0 ? n + count : n;
}

export function prettyJsonOrRaw(body: string): string {
  try {
    return JSON.stringify(JSON.parse(body), null, 2);
  } catch {
    return body;
  }
}
