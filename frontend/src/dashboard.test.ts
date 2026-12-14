import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  blobForCapturedBody,
  downloadDisabledReason,
  filenameForCapturedBody,
} from "./components/network/downloadCapturedBody.ts";
import { groupRequestsByPage, resolvePageRow } from "./components/network/pages.ts";
import { parseQueryParams, parseRequestFields } from "./components/network/requestParts.ts";

const BOUNDARY = "----WebKitFormBoundaryaAYLUMoWjD8Dkzfy";
const MULTIPART = [
  ["include_landline", "true"],
  ["property_ids", "[1,2,3]"],
  ["state", "ca"],
]
  .flatMap(([name, value]) => [`--${BOUNDARY}`, `Content-Disposition: form-data; name="${name}"`, "", value])
  .concat([`--${BOUNDARY}--`, ""])
  .join("\r\n");

describe("dashboard", () => {
  it("parses query strings, urlencoded and multipart bodies", () => {
    assert.deepEqual(parseQueryParams("https://ex.com/x?a=1&a=2&b=hello%20world"), [
      { name: "a", value: "1" },
      { name: "a", value: "2" },
      { name: "b", value: "hello world" },
    ]);
    const form = parseRequestFields("a=1&b=two%20x", "application/x-www-form-urlencoded; charset=UTF-8");
    assert.deepEqual(form.fields.map((f) => [f.name, f.value]), [["a", "1"], ["b", "two x"]]);
    assert.deepEqual(parseRequestFields('{"a":1}', "application/json").fields, []);
    // The boundary comes from the header, or from the body when the header lacks it.
    for (const ct of [`multipart/form-data; boundary=${BOUNDARY}`, null]) {
      const parsed = parseRequestFields(MULTIPART, ct);
      assert.equal(parsed.kind, "multipart");
      assert.deepEqual(parsed.fields.map((f) => [f.name, f.value, Boolean(f.json)]), [
        ["include_landline", "true", false],
        ["property_ids", "[1,2,3]", true],
        ["state", "ca", false],
      ]);
    }
  });

  it("groups requests under the page row that ends each page", () => {
    const page = (id: string, url: string, t: number) => ({ request_id: id, source: "page", url, page_url: url, wall_time: t });
    const req = (id: string, t: number, pageUrl = "") => ({ request_id: id, url: `https://a.test/${id}`, page_url: pageUrl, wall_time: t });
    const rows = [req("r1", 1), page("p1", "https://a.test/", 2), req("r2", 3, "https://b.test"), page("p2", "https://b.test/", 4), req("late", 9)];
    const segments = groupRequestsByPage(rows);
    assert.deepEqual(segments.map((s) => [s.pageId, s.requests.map((r) => r.request_id)]), [
      ["p1", ["r1", "p1"]],
      ["p2", ["r2", "p2", "late"]],
    ]);
    assert.equal(resolvePageRow(rows, "r2")?.request_id, "p2");
    assert.equal(resolvePageRow(rows, "p1")?.request_id, "p1");
    assert.equal(resolvePageRow([req("x", 1)], "x"), null);
  });

  it("names and decodes downloaded bodies", async () => {
    const name = (url: string, contentType: string, body: string) => filenameForCapturedBody({ url, contentType, body });
    assert.equal(name("https://cdn.example/a/page.html", "text/html", "<html></html>"), "page.html");
    assert.equal(name("https://api.example/v1/listings", "application/json", "[]"), "listings.json");
    assert.equal(name("https://x.example/foo*bar+baz", "text/html", "<html></html>"), "foo_bar_baz.html");
    const blob = blobForCapturedBody({ body: Buffer.from("PNG-BYTES").toString("base64"), contentType: "image/png", base64: true });
    assert.equal(blob.type, "image/png");
    assert.equal(await blob.text(), "PNG-BYTES");
    assert.equal(downloadDisabledReason(""), "No response body stored.");
  });
});
