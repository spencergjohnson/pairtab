import { looksLikeFlight } from "./flightParse";
import { looksLikeJsonValue } from "./requestParts";

export type BodyKind = "json" | "html" | "flight" | "javascript" | "text";


export function detectBodyKind(
  body: string,
  contentType?: string | null,
): BodyKind {
  const ct = (contentType || "").toLowerCase();
  const trimmed = (body || "").trim();
  if (ct.includes("text/html") || ct.includes("application/xhtml")) return "html";
  if (/^<!DOCTYPE\s+html/i.test(trimmed) || /^<html[\s>]/i.test(trimmed)) return "html";
  // Flight/RSC before javascript MIME so mislabeled streams still open the tree.
  if (looksLikeFlight(body || "", contentType)) return "flight";
  if (ct.includes("application/json") || ct.includes("+json") || looksLikeJsonValue(trimmed)) return "json";
  if (ct.includes("javascript") || ct.includes("ecmascript")) return "javascript";
  return "text";
}


export function toJsonPath(path: string): string {
  const p = (path || "").trim();
  if (!p || p.startsWith("$")) return p || "$";
  return p.startsWith("[") ? `$${p}` : `$.${p}`;
}
