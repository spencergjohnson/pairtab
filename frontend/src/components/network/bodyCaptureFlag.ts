export type BodyCaptureKind = "ok" | "empty";

export function bodyCaptureFlag(row: { has_response_body?: boolean }): { kind: BodyCaptureKind; title: string } {
  return row.has_response_body
    ? { kind: "ok", title: "response body captured" }
    : { kind: "empty", title: "no response body" };
}
