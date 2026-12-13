const UNITS = ["B", "KB", "MB", "GB", "TB", "PB"] as const;

/**
 * Formats a byte count into a concise human-readable unit string.
 */
export function fmtBytes(bytes: number): string {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return "0 B";
  let value = n;
  let idx = 0;
  while (value >= 1024 && idx < UNITS.length - 1) {
    value /= 1024;
    idx += 1;
  }
  if (idx === 0) return `${Math.round(value)} B`;
  return `${value >= 100 ? value.toFixed(0) : value >= 10 ? value.toFixed(1) : value.toFixed(2)} ${UNITS[idx]}`;
}

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

function toDateFromUnixSeconds(ts: number): Date | null {
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return null;
  const d = new Date(n * 1000);
  return Number.isNaN(d.getTime()) ? null : d;
}

/**
 * Formats a Unix timestamp (seconds) as `YYYY-MM-DD`, or `—` when unset.
 */
export function fmtDate(ts: number): string {
  const d = toDateFromUnixSeconds(ts);
  if (!d) return "—";
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

/**
 * Formats a Unix timestamp (seconds) as local `YYYY-MM-DD HH:MM`, or `—` when unset.
 */
export function fmtTs(ts: number): string {
  const d = toDateFromUnixSeconds(ts);
  if (!d) return "—";
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

/**
 * Parses an ISO-8601 timestamp string and formats it as local `YYYY-MM-DD HH:MM`.
 */
export function fmtIsoLocal(iso: string): string {
  const s = String(iso || "").trim();
  if (!s) return "";
  const d = new Date(s);
  if (Number.isNaN(d.getTime())) return s;
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}
