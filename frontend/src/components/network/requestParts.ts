export type NameValue = { name: string; value: string };


export type RequestField = {
  name: string;
  value: string;

  json?: boolean;

  filename?: string;
};

export type ParsedRequestFields = {
  kind: "urlencoded" | "multipart" | "none";
  fields: RequestField[];
};

const NO_FIELDS: ParsedRequestFields = { kind: "none", fields: [] };


export function parseUrlParts(url: string | null | undefined) {
  try {
    const u = new URL(url || "");
    return {
      scheme: u.protocol.replace(/:$/, ""),
      host: u.host,
      path: u.pathname || "/",
      query: u.search.replace(/^\?/, ""),
      hash: u.hash.replace(/^#/, ""),
    };
  } catch {
    return { scheme: "", host: "", path: "", query: "", hash: "" };
  }
}


export function parseQueryParams(url: string | null | undefined): NameValue[] {
  try {
    return [...new URL(url || "").searchParams].map(([name, value]) => ({ name, value }));
  } catch {
    return [];
  }
}


export function headerValue(
  headers: Record<string, string> | null | undefined,
  name: string,
): string | null {
  const want = name.toLowerCase();
  for (const [k, v] of Object.entries(headers || {})) {
    if (k.toLowerCase() === want) return v ?? null;
  }
  return null;
}


export function looksLikeJsonValue(value: string): boolean {
  const t = (value || "").trim();
  if (!((t.startsWith("{") && t.endsWith("}")) || (t.startsWith("[") && t.endsWith("]")))) return false;
  try {
    JSON.parse(t);
    return true;
  } catch {
    return false;
  }
}


export function fieldValuePreview(value: string, max = 80): string {
  const t = (value || "").trim();
  if (looksLikeJsonValue(t)) {
    const parsed = JSON.parse(t) as unknown;
    if (Array.isArray(parsed)) {
      const head = parsed.slice(0, 3).map((x) => JSON.stringify(x)).join(", ");
      return `[${head}${parsed.length > 3 ? ", …" : ""}] · ${parsed.length} items`;
    }
    const keys = Object.keys(parsed as Record<string, unknown>);
    return `{${keys.slice(0, 4).join(", ")}${keys.length > 4 ? ", …" : ""}} · ${keys.length} keys`;
  }
  return t.length <= max ? t : t.slice(0, max - 1) + "…";
}

/** Sniffed from the body when Content-Type has no boundary. */
export function extractMultipartBoundary(
  contentType: string | null | undefined,
  postData?: string | null,
): string | null {
  const m = /boundary\s*=\s*(?:"([^"]+)"|([^;\s]+))/i.exec(contentType || "");
  if (m) return (m[1] || m[2] || "").trim() || null;
  if (contentType && !contentType.toLowerCase().includes("multipart/")) return null;
  const line = ((postData || "").split(/\r?\n/, 1)[0] || "").trim();
  if (!line.startsWith("--") || line.length <= 2) return null;
  return line.slice(2).replace(/--$/, "") || null;
}

function parseMultipartFormBody(postData: string, contentType: string | null | undefined): ParsedRequestFields {
  const boundary = extractMultipartBoundary(contentType, postData);
  if (!boundary) return NO_FIELDS;
  const fields: RequestField[] = [];
  for (let part of postData.replace(/\r\n/g, "\n").split(`--${boundary}`)) {
    if (part.startsWith("--")) break;
    part = part.replace(/^\n/, "");
    if (!part.trim()) continue;
    part = part.replace(/\n$/, "");
    const sep = part.indexOf("\n\n");
    if (sep < 0) continue;
    const body = part.slice(sep + 2).replace(/\n$/, "");
    const disp = part.slice(0, sep).split("\n")
      .find((l) => l.toLowerCase().startsWith("content-disposition:")) || "";
    const name = /name="([^"]*)"/i.exec(disp)?.[1];
    if (name == null) continue;
    const filename = /filename="([^"]*)"/i.exec(disp)?.[1];
    fields.push(filename != null
      ? { name, value: body, filename }
      : { name, value: body, json: looksLikeJsonValue(body) || undefined });
  }
  return fields.length ? { kind: "multipart", fields } : NO_FIELDS;
}

export function parseRequestFields(
  postData: string | null | undefined,
  contentType: string | null | undefined,
): ParsedRequestFields {
  if (!postData) return NO_FIELDS;
  const ct = (contentType || "").toLowerCase();
  if (ct.includes("application/x-www-form-urlencoded")) {
    const fields = [...new URLSearchParams(postData)].map(([name, value]) => ({
      name,
      value,
      json: looksLikeJsonValue(value) || undefined,
    }));
    return { kind: "urlencoded", fields };
  }
  if (ct.includes("multipart/form-data") || (!ct && /^--+[A-Za-z0-9'()+_,\-./:=?]+\r?\n/.test(postData))) {
    return parseMultipartFormBody(postData, contentType);
  }
  if (!ct.includes("json") && postData.trimStart().startsWith("--")) {
    return parseMultipartFormBody(postData, contentType);
  }
  return NO_FIELDS;
}

export function formatFieldLines(fields: RequestField[]): string {
  return fields
    .map((f) => {
      if (f.filename) return `${f.name}=[file:${f.filename}]`;
      if (f.json) {
        try {
          return `${f.name}=${JSON.stringify(JSON.parse(f.value), null, 2)}`;
        } catch {
          // Not JSON; use the raw value.
        }
      }
      return `${f.name}=${f.value}`;
    })
    .join("\n");
}

export function headerRows(headers: Record<string, string> | null | undefined): NameValue[] {
  return Object.entries(headers || {}).flatMap(([name, value]) =>
    name.toLowerCase() === "set-cookie"
      ? (value || "").split("\n").map((s) => s.trim()).filter(Boolean).map((v) => ({ name, value: v }))
      : [{ name, value: value ?? "" }],
  );
}

// Missing Cookie is filled from the jar at export time.
export function mergeCookieFromExportHeaders(
  detailHeaders: Record<string, string> | null | undefined,
  exportTemplate: Record<string, unknown> | null | undefined,
): Record<string, string> {
  const headers = { ...(detailHeaders || {}) };
  if (headerValue(headers, "cookie") != null) return headers;
  const req = exportTemplate?.request as { headers?: Record<string, string> } | undefined;
  const cookie = headerValue(req?.headers, "cookie");
  if (cookie) headers["Cookie"] = cookie;
  return headers;
}

export function formatHeaderLines(rows: NameValue[]): string {
  return rows.map((r) => `${r.name}: ${r.value}`).join("\n");
}

export function formatQueryString(rows: NameValue[]): string {
  return new URLSearchParams(rows.map((r) => [r.name, r.value])).toString();
}
