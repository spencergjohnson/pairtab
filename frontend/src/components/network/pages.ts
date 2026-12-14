export function isPageRow(row: { source?: string | null }): boolean {
  return row.source === "page";
}

function normUrl(url: string | null | undefined): string {
  return (url || "").trim().replace(/\/$/, "");
}

export type PageRow = {
  request_id: string;
  source?: string | null;
  page_url?: string | null;
  url?: string;
  wall_time?: number | null;
};

export type PageSegment<T extends PageRow = PageRow> = {
  index: number;
  pageId: string;
  pageUrl: string;
  wallTime: number | null;
  requests: T[];
};

/** A page row's wall_time is the end of that page (taken on navigation), not the start. */
export function groupRequestsByPage<T extends PageRow>(rows: T[]): PageSegment<T>[] {
  const pages = rows.filter(isPageRow).sort((a, b) => (a.wall_time ?? 0) - (b.wall_time ?? 0));
  const buckets: T[][] = pages.map(() => []);
  for (const row of pages.length ? rows : []) {
    const t = row.wall_time ?? 0;
    const idx = pages.findIndex((p) => t <= (p.wall_time ?? 0));
    buckets[idx < 0 ? pages.length - 1 : idx].push(row);
  }

  return pages.map((page, index) => ({
    index,
    pageId: page.request_id,
    pageUrl: page.page_url || page.url || "",
    wallTime: page.wall_time ?? null,
    requests: buckets[index],
  }));
}


export function resolvePageRow<T extends PageRow>(
  rows: T[],
  selectedId: string | null,
  selectedPageUrl?: string | null,
): T | null {
  const pages = rows.filter(isPageRow);
  if (!pages.length) return null;
  const selected = rows.find((r) => r.request_id === selectedId);
  if (selected && isPageRow(selected)) return selected;
  const url = normUrl(selectedPageUrl || selected?.page_url || selected?.url);
  const matching = url ? pages.filter((p) => normUrl(p.page_url || p.url) === url) : [];
  const pool = matching.length ? matching : pages;
  return pool.reduce((best, row) => ((row.wall_time ?? 0) >= (best.wall_time ?? 0) ? row : best));
}
