import type { PoolTrendsPayload, PublicPoolShowcase, PublicPoolTrends } from "../types/ippool";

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

/**
 * Returns true when a latency metric is a finite positive number (> 0 ms).
 */
export function isValidLatency(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

/**
 * Formats a finite positive latency in milliseconds, or `—` when absent/invalid/non-positive.
 */
export function fmtLatencyMs(value: unknown): string {
  return isValidLatency(value) ? `${Math.round(value)} ms` : "—";
}

/**
 * Computes an outlier-resistant linear-interpolated percentile (p in [0, 1]) over finite positive latencies.
 */
export function calcPercentile(values: ReadonlyArray<unknown>, p: number): number | null {
  const valid = values
    .filter((v): v is number => isValidLatency(v))
    .sort((a, b) => a - b);
  if (valid.length === 0) return null;
  if (valid.length === 1) return valid[0];
  const clamped = Math.min(1, Math.max(0, p));
  const idx = clamped * (valid.length - 1);
  const lo = Math.floor(idx);
  const hi = Math.ceil(idx);
  if (lo === hi) return valid[lo];
  return valid[lo] + (valid[hi] - valid[lo]) * (idx - lo);
}

export interface ResolvedShowcaseLatency {
  hasCurated: boolean;
  p50: number | null;
  p90: number | null;
  avg: number | null;
  headline: number | null;
}

/**
 * Extracts curated P50/P90 and pool average latencies from PublicPoolShowcase.
 */
export function resolveShowcaseLatency(
  showcase: PublicPoolShowcase | null | undefined
): ResolvedShowcaseLatency {
  if (!showcase) {
    return { hasCurated: false, p50: null, p90: null, avg: null, headline: null };
  }
  const se = showcase.share_export as Partial<PublicPoolShowcase["share_export"]> | undefined;
  const hasCurated =
    (se != null && ("p50_latency_ms" in se || "p90_latency_ms" in se)) ||
    "p50_latency_ms" in showcase ||
    "p90_latency_ms" in showcase;
  const rawP50 = se?.p50_latency_ms ?? showcase.p50_latency_ms ?? null;
  const rawP90 = se?.p90_latency_ms ?? showcase.p90_latency_ms ?? null;
  const rawAvg = showcase.avg_latency_ms ?? se?.avg_latency_ms ?? null;
  const p50 = isValidLatency(rawP50) ? rawP50 : null;
  const p90 = isValidLatency(rawP90) ? rawP90 : null;
  const avg = isValidLatency(rawAvg) ? rawAvg : null;
  return {
    hasCurated,
    p50,
    p90,
    avg,
    headline: hasCurated ? p50 : avg,
  };
}

export interface TrendSummaryBadge {
  label: string;
  value: string;
  tone: "ok" | "warn" | "accent" | "neutral";
}

export interface ResolvedLatencyTrendView {
  hasP50OrP90: boolean;
  currentP50: number | null;
  currentP90: number | null;
  currentAvg: number | null;
  headline: string;
  headlineValue: string;
  summaryBadges: TrendSummaryBadge[];
  series: Array<{ name: string; color: string; values: Array<number | null> }>;
}

function latestValidValue(arr: Array<number | null> | undefined): number | null {
  if (!Array.isArray(arr)) return null;
  for (let i = arr.length - 1; i >= 0; i -= 1) {
    if (isValidLatency(arr[i])) return arr[i] as number;
  }
  return null;
}

function toChartLatencySeriesValues(arr: Array<number | null> | undefined): Array<number | null> {
  if (!Array.isArray(arr)) return [];
  return arr.map((v) => (isValidLatency(v) ? Math.round(v) : null));
}

/**
 * Resolves P50 / P90 / Avg latency chart series and summary badges for telemetry trend charts.
 */
export function resolveLatencyTrendView(
  trends: PublicPoolTrends | PoolTrendsPayload | null | undefined,
  options?: { publicLabel?: boolean }
): ResolvedLatencyTrendView {
  const summary = trends?.summary;
  const hasP50OrP90 = Boolean(
    summary && ("current_p50_latency_ms" in summary || "current_p90_latency_ms" in summary)
  ) || Array.isArray(trends?.p50_latency_ms) || Array.isArray(trends?.p90_latency_ms);

  const currentP50 = isValidLatency(summary?.current_p50_latency_ms)
    ? summary.current_p50_latency_ms
    : latestValidValue(trends?.p50_latency_ms);
  const currentP90 = isValidLatency(summary?.current_p90_latency_ms)
    ? summary.current_p90_latency_ms
    : latestValidValue(trends?.p90_latency_ms);
  const currentAvg = isValidLatency(summary?.current_avg_latency_ms)
    ? summary.current_avg_latency_ms
    : latestValidValue(trends?.avg_latency_ms) ??
      (isValidLatency(summary?.avg_latency_ms) ? summary.avg_latency_ms : null);

  const p50Values = toChartLatencySeriesValues(trends?.p50_latency_ms);
  const p90Values = toChartLatencySeriesValues(trends?.p90_latency_ms);
  const avgValues = toChartLatencySeriesValues(trends?.avg_latency_ms);

  const hasP50Series = p50Values.some((v) => v !== null);
  const hasP90Series = p90Values.some((v) => v !== null);
  const hasAvgSeries = avgValues.some((v) => v !== null);

  const series: Array<{ name: string; color: string; values: Array<number | null> }> = [];
  if (hasP50Series) {
    series.push({ name: "P50 中位", color: "var(--ok)", values: p50Values });
  }
  if (hasP90Series) {
    series.push({ name: "P90 分位", color: "var(--warn)", values: p90Values });
  }
  if (hasAvgSeries) {
    series.push({
      name: hasP50OrP90 ? "24h 均值" : "平均延迟",
      color: "var(--accent)",
      values: avgValues,
    });
  }

  const summaryBadges: TrendSummaryBadge[] = hasP50OrP90
    ? [
        { label: "P50", value: fmtLatencyMs(currentP50), tone: "ok" },
        { label: "P90", value: fmtLatencyMs(currentP90), tone: "warn" },
        { label: "均值", value: fmtLatencyMs(currentAvg), tone: "neutral" },
      ]
    : [];

  const headline = hasP50OrP90
    ? options?.publicLabel
      ? "全球探测延迟趋势 (P50 / P90)"
      : "探测延迟趋势 (P50 / P90)"
    : options?.publicLabel
      ? "全球平均探测延迟趋势"
      : "平均探测延迟趋势";

  const headlineValue = hasP50OrP90 ? fmtLatencyMs(currentP50) : fmtLatencyMs(currentAvg);

  return {
    hasP50OrP90,
    currentP50,
    currentP90,
    currentAvg,
    headline,
    headlineValue,
    summaryBadges,
    series,
  };
}
