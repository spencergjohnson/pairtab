type Props = {
  proxy: string;
  onProxyChange: (v: string) => void;
  compact?: boolean;
  clearProxy?: boolean;
  onClearProxyChange?: (v: boolean) => void;
};

export default function ProxyEgressFields({ proxy, onProxyChange, compact, clearProxy, onClearProxyChange }: Props) {
  return (
    <div className={compact ? "w-full space-y-1.5" : "contents"}>
      <div className={compact ? "flex flex-wrap items-center gap-1.5 w-full" : "contents"}>
        {!compact && <span className="text-sm text-slate-400">proxy:</span>}
        <input
          value={proxy}
          onChange={(e) => onProxyChange(e.target.value)}
          disabled={Boolean(clearProxy)}
          placeholder={compact ? "proxy · empty keeps current" : "optional socks5://user:pass@host:1080"}
          className={`input-chrome px-2 py-1 font-mono flex-1 ${compact ? "text-xs min-w-0" : "text-sm max-w-md"}`}
        />
      </div>
      {onClearProxyChange && (
        <label className="flex items-center gap-1.5 text-xs text-slate-400 cursor-pointer">
          <input type="checkbox" checked={Boolean(clearProxy)} onChange={(e) => onClearProxyChange(e.target.checked)} />
          clear proxy on launch
        </label>
      )}
    </div>
  );
}
