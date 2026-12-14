import { useCallback, useRef, useState } from "react";
import { copyText } from "../../copyText";
import type { NetworkExport, NetworkRequestDetail } from "../../api";
import type { NetExportTab } from "./NetworkRequestInspector";

type Loaders = {
  loadDetail: (requestId: string) => Promise<NetworkRequestDetail>;
  loadExport: (requestId: string) => Promise<NetworkExport>;
};

export function useInspectRequest({ loadDetail, loadExport }: Loaders) {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [netDetail, setNetDetail] = useState<NetworkRequestDetail | null>(null);
  const [netExport, setNetExport] = useState<NetworkExport | null>(null);
  const [netTab, setNetTab] = useState<NetExportTab>("response");
  const [copyMessage, setCopyMessage] = useState<string | null>(null);
  const loadersRef = useRef<Loaders>({ loadDetail, loadExport });
  loadersRef.current = { loadDetail, loadExport };

  const clear = useCallback(() => {
    setSelectedId(null);
    setNetDetail(null);
    setNetExport(null);
    setCopyMessage(null);
  }, []);

  const select = useCallback(async (requestId: string, opts?: { tab?: NetExportTab }) => {
    setSelectedId(requestId);
    setNetTab(opts?.tab ?? "response");
    setCopyMessage(null);
    setNetDetail(null);
    setNetExport(null);
    const { loadDetail: getD, loadExport: getE } = loadersRef.current;
    const [detail, exported] = await Promise.all([getD(requestId), getE(requestId)]);
    setNetDetail(detail);
    setNetExport(exported);
  }, []);

  const copyTemplate = useCallback(async () => {
    if (!netExport) return;
    setNetTab("json");
    const result = await copyText(JSON.stringify(netExport.template, null, 2));
    setCopyMessage(result.ok ? "json copied" : result.reason);
  }, [netExport]);

  return { selectedId, netDetail, netExport, netTab, setNetTab, copyMessage, setCopyMessage, select, clear, copyTemplate };
}
