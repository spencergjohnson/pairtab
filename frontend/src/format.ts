export function fmtWhen(v: unknown, empty = "—"): string {
  if (v == null || v === "") return empty;
  if (typeof v === "number") {
    if (!Number.isFinite(v) || v === 0) return empty;
    try {
      return new Date(v * 1000).toLocaleString();
    } catch {
      return empty;
    }
  }
  const s = String(v);
  const d = new Date(s);
  if (!Number.isNaN(d.getTime())) return d.toLocaleString();
  return s;
}

export function fmtBytes(n: number | null | undefined): string {
  if (n == null || !Number.isFinite(n) || n < 0) return "—";
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = n;
  let i = -1;
  do {
    v /= 1024;
    i += 1;
  } while (v >= 1024 && i < units.length - 1);
  return `${v.toFixed(v >= 10 || i === 0 ? 0 : 1)} ${units[i]}`;
}
