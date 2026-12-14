import type { PoolStats as Stats } from "../api";

export default function PoolStats({ stats }: { stats: Stats | null }) {
  if (!stats) return <div className="text-slate-400 text-sm">Loading…</div>;
  const items: [string, number, string][] = [
    ["Total", stats.total, "text-slate-100"],
    ["Available", stats.available, "text-ok"],
    ["Leased", stats.leased, "text-busy"],
  ];
  return (
    <div className="stat-readout text-sm">
      {items.map(([label, value, color]) => (
        <div key={label} className="stat-item">
          <span className="text-slate-400 text-xs font-semibold uppercase tracking-wider">
            {label}
          </span>
          <span className={`text-2xl font-semibold tabular-nums ${color}`}>{value}</span>
        </div>
      ))}
    </div>
  );
}
