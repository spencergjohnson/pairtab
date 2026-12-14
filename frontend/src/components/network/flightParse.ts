export type FlightChunk = {
  id: string;
  kind: "data" | "html" | "meta";
  raw: string;

  value?: unknown;
  size: number;
};

const ROW_START = /^([0-9a-z]+):(.*)$/;

export function looksLikeFlight(body: string, contentType?: string | null): boolean {
  const ct = (contentType || "").toLowerCase();
  if (ct.includes("text/x-component") || ct.includes("text/x-flight")) return true;
  return body.split("\n", 40).filter((line) => ROW_START.test(line)).length >= 2;
}

function classifyPayload(payload: string): Pick<FlightChunk, "kind" | "value"> {
  const trimmed = payload.trim();
  // HTML/text blob: T<hexLen>,<content>
  if (/^T[0-9a-fA-F]+,/.test(trimmed)) return { kind: "html", value: trimmed.slice(trimmed.indexOf(",") + 1) };
  try {
    return { kind: "data", value: JSON.parse(trimmed) as unknown };
  } catch {
    return { kind: "meta" };
  }
}


export function parseFlightBody(body: string): FlightChunk[] {
  const rows: { id: string; payload: string }[] = [];
  for (const line of body.split("\n")) {
    const m = ROW_START.exec(line);
    if (m) rows.push({ id: m[1], payload: m[2] });
    else if (rows.length > 0) rows[rows.length - 1].payload += `\n${line}`;
  }
  return rows.map(({ id, payload }) => ({ id, raw: payload, size: payload.length, ...classifyPayload(payload) }));
}

export function flightDataChunks(chunks: FlightChunk[]): FlightChunk[] {
  return chunks.filter((c) => c.kind === "data").sort((a, b) => b.size - a.size);
}

export function flightHtmlChunks(chunks: FlightChunk[]): FlightChunk[] {
  return chunks.filter((c) => c.kind === "html");
}
