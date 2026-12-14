import { detectBodyKind } from "./bodyKind";

const HAS_EXT = /\.[A-Za-z0-9]{2,5}$/;

/** Strip MIME parameters (`text/html; charset=utf-8` → `text/html`). */
export function mediaType(contentType?: string | null): string {
  return (contentType || "").split(";", 1)[0].trim().toLowerCase();
}

const MIME_EXT: [string, string][] = [
  ["jpeg", ".jpg"], ["jpg", ".jpg"], ["png", ".png"], ["webp", ".webp"], ["gif", ".gif"], ["svg", ".svg"],
  ["pdf", ".pdf"], ["zip", ".zip"], ["css", ".css"],
];
const KIND_EXT: Record<string, string> = { html: ".html", json: ".json", javascript: ".js", flight: ".txt" };
const KIND_TYPE: Record<string, string> = { html: "text/html", json: "application/json", javascript: "text/javascript" };

export function extForCapturedBody(body: string, contentType?: string | null): string {
  const mime = mediaType(contentType);
  const hit = MIME_EXT.find(([needle]) => mime.includes(needle));
  if (hit) return hit[1];
  if (mime.includes("xml") && !mime.includes("xhtml")) return ".xml";
  if (mime === "application/octet-stream") return ".bin";
  const kindExt = KIND_EXT[detectBodyKind(body || "", contentType)];
  if (kindExt) return kindExt;
  const sub = mime.startsWith("text/") ? "" : (mime.split("/")[1] || "").replace(/[^a-z0-9]+/g, "");
  return sub && sub.length <= 5 ? `.${sub}` : ".txt";
}

function blobType(body: string, contentType?: string | null, base64?: boolean): string {
  const mime = mediaType(contentType);
  if (mime) return mime;
  if (base64) return "application/octet-stream";
  return KIND_TYPE[detectBodyKind(body || "", contentType)] || "text/plain";
}

function lastPathSegment(url: string): string {
  if (url.toLowerCase().startsWith("data:")) return "";
  let path = url;
  try {
    path = new URL(url).pathname;
  } catch {

  }
  return path.split("/").filter(Boolean).pop() || "";
}

const sanitizeFilenamePart = (name: string) => name.replace(/[^A-Za-z0-9._-]/g, "_").replace(/^\.+/, "");

export function filenameForCapturedBody(opts: {
  url?: string | null;
  contentType?: string | null;
  body?: string | null;
  requestId?: string | null;
}): string {
  const ext = extForCapturedBody(opts.body || "", opts.contentType);
  const id = sanitizeFilenamePart(opts.requestId || "").slice(0, 32);
  const name = sanitizeFilenamePart(lastPathSegment(opts.url || "")) || (id ? `response-${id}` : "response");
  return (HAS_EXT.test(name) ? name.replace(HAS_EXT, ext) : name + ext).slice(0, 180);
}

export function blobForCapturedBody(opts: { body: string; contentType?: string | null; base64?: boolean }): Blob {
  const type = blobType(opts.body, opts.contentType, opts.base64);
  if (opts.base64) {
    try {
      return new Blob([Uint8Array.from(atob(opts.body), (c) => c.charCodeAt(0))], { type });
    } catch {
      return new Blob([opts.body], { type: "text/plain" });
    }
  }
  return new Blob([opts.body], { type });
}


export function saveBlob(blob: Blob, filename: string): void {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  URL.revokeObjectURL(a.href);
}

export function downloadDisabledReason(body?: string | null): string | null {
  return body ? null : "No response body stored.";
}

export function downloadCapturedBody(opts: {
  body: string;
  contentType?: string | null;
  base64?: boolean;
  url?: string | null;
  requestId?: string | null;
}): void {
  saveBlob(blobForCapturedBody(opts), filenameForCapturedBody(opts));
}
