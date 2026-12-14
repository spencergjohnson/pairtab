import type { ConnectionPath } from "../connectionPath";

export default function ConnectionPathChip({ path }: { path?: ConnectionPath | null }) {
  if (!path?.hops?.length) return null;
  return (
    <p className="font-mono text-[11px] text-slate-300" title={path.summary}>
      {path.hops.map((h, i) => (
        <span key={`${h.role}-${i}`}>
          {i > 0 && <span className="text-slate-600"> → </span>}
          <span className="text-slate-400" title={h.detail}>
            {h.label}
          </span>
        </span>
      ))}
    </p>
  );
}
