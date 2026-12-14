import { isHtmlNetworkRow } from "../../api";

export type NetworkTypeFilter = "all" | "html" | "document" | "xhr" | "script" | "image";

type Row = { resource_type?: string | null; mime_type?: string | null };

/** Image rows (svg counts as a document, not an image). */
export function isNetworkImageRow(row: Row): boolean {
  const mime = (row.mime_type || "").toLowerCase();
  return !mime.includes("svg") && (row.resource_type === "Image" || mime.startsWith("image/"));
}

export function rowMatchesTypeFilter(row: Row, typeFilter: NetworkTypeFilter): boolean {
  if (typeFilter === "html") return isHtmlNetworkRow(row);
  if (typeFilter === "document") return row.resource_type === "Document";
  if (typeFilter === "xhr") return row.resource_type === "XHR" || row.resource_type === "Fetch";
  if (typeFilter === "script") return row.resource_type === "Script";
  if (typeFilter === "image") return isNetworkImageRow(row);
  return !isNetworkImageRow(row);
}

export const NETWORK_TYPE_FILTERS: { key: NetworkTypeFilter; label: string; title: string }[] = [
  { key: "all", label: "All", title: "All buffered requests except images" },
  { key: "html", label: "HTML", title: "Document navigations or HTML mime" },
  { key: "document", label: "Document", title: "CDP resource_type Document" },
  { key: "xhr", label: "XHR/Fetch", title: "XHR and Fetch only" },
  { key: "script", label: "Script", title: "CDP resource_type Script (lazy body)" },
  { key: "image", label: "Images", title: "Image requests (hidden from All)" },
];
