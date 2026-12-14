import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fmtWhen } from "../../format";
import type { NetworkRequestDetail, NetworkRequestSummary } from "../../api";
import type { CapturePreviewProps, ShotKind } from "./CapturePreview";
import { isPageRow, resolvePageRow } from "./pages";


type ShotSource = {
  srcForKind?: (kind: ShotKind, requestId: string | null) => string | null;
  fetchBlob?: (kind: ShotKind, requestId: string | null) => Promise<Blob>;
};

export function useCapturePreview({
  rows,
  selectedId,
  selectedDetail,
  emptyBodyMessage,
  shots,
}: {
  rows: NetworkRequestSummary[];
  selectedId: string | null;
  selectedDetail: NetworkRequestDetail | null;
  emptyBodyMessage?: string;
  shots: ShotSource;
}): CapturePreviewProps {
  const pageRow = useMemo(
    () => resolvePageRow(rows, selectedId, selectedDetail?.page_url || selectedDetail?.url),
    [rows, selectedId, selectedDetail?.page_url, selectedDetail?.url],
  );
  const pageId = pageRow?.request_id ?? null;
  const selectedIsPage = rows.some((r) => r.request_id === selectedId && isPageRow(r));

  const [shotKind, setShotKind] = useState<ShotKind | null>(null);
  const [shotGen, setShotGen] = useState(0);
  const [shotUrl, setShotUrl] = useState<string | null>(null);
  const [shotLoading, setShotLoading] = useState(false);
  const [shotError, setShotError] = useState<string | null>(null);
  const shotObjRef = useRef<string | null>(null);

  useEffect(() => {
    setShotKind(null);
    setShotError(null);
  }, [selectedId]);

  useEffect(() => {
    const fetchBlob = shots.fetchBlob;
    if (!shotKind || !fetchBlob) return;
    let revoked = false;
    setShotLoading(true);
    setShotError(null);
    void (async () => {
      try {
        const blob = await fetchBlob(shotKind, pageId);
        if (revoked) return;
        const obj = URL.createObjectURL(blob);
        if (shotObjRef.current) URL.revokeObjectURL(shotObjRef.current);
        shotObjRef.current = obj;
        setShotUrl(obj);
      } catch (e) {
        if (revoked) return;
        if (shotObjRef.current) {
          URL.revokeObjectURL(shotObjRef.current);
          shotObjRef.current = null;
        }
        setShotUrl(null);
        setShotError(e instanceof Error ? e.message : String(e));
      } finally {
        if (!revoked) setShotLoading(false);
      }
    })();
    return () => {
      revoked = true;
    };
  }, [shotKind, shotGen, pageId, shots.fetchBlob]);

  useEffect(() => () => {
    if (shotObjRef.current) URL.revokeObjectURL(shotObjRef.current);
  }, []);

  const onKindChange = useCallback((kind: ShotKind) => setShotKind(kind), []);

  return {
    selectedId,
    selectedIsPage,
    rawBody: selectedDetail?.response_body || "",
    rawContentType: selectedDetail?.mime_type,
    rawBaseUrl: selectedDetail?.url ?? selectedDetail?.page_url,
    rawBodyBase64: Boolean(selectedDetail?.response_body_base64),
    emptyBodyMessage,
    pageCaption: pageRow && [pageRow.page_url || pageRow.url, fmtWhen(pageRow.wall_time, "")].filter(Boolean).join(" · "),
    shots: {
      available: Boolean(pageRow),
      src: shots.fetchBlob ? shotUrl : undefined,
      srcForKind: shots.srcForKind ? (kind) => shots.srcForKind?.(kind, pageId) ?? null : undefined,
      loading: shots.fetchBlob ? shotLoading : false,
      error: shotError,
      onRetry: shots.fetchBlob ? () => setShotGen((n) => n + 1) : undefined,
      onKindChange,
    },
  };
}
