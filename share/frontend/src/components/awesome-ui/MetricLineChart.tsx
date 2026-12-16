// Source: awesome-ui v3.19.0 llms.txt #251
import React, { useState } from "react";

export interface MetricSeries {
  /** series name shown in the legend */
  name: string;
  /** line color (any CSS color) */
  color: string;
  /** one value per point, aligned with `labels` */
  values: Array<number | null>;
}

export interface MetricSummaryBadge {
  label: string;
  value: string;
  tone?: "ok" | "warn" | "accent" | "neutral";
}

export interface MetricLineChartProps {
  /** metric headline, e.g. "Active users" */
  headline?: string;
  /** current aggregate value shown big (mono) */
  value?: string;
  /** delta vs previous period, e.g. "+12.4%" */
  delta?: string;
  /** direction of the delta chip */
  deltaTone?: "up" | "down" | "flat";
  /** optional compact telemetry summary pills (e.g. P50 / P90 / Mean) */
  summaryBadges?: MetricSummaryBadge[];
  /** time-range pills, e.g. ["24h", "7d", "30d", "90d"] */
  ranges?: string[];
  /** default active range key */
  defaultRange?: string;
  /** x labels, one per data point */
  labels?: string[];
  /** one or more line series */
  series?: MetricSeries[];
  /** unit appended to tooltip values */
  unit?: string;
  emptyText?: string;
  onRangeChange?: (range: string) => void;
  className?: string;
}

const BADGE_TONE: Record<NonNullable<MetricSummaryBadge["tone"]>, string> = {
  ok: "bg-[var(--ok-wash)] text-[var(--ok)]",
  warn: "bg-[var(--warn-wash)] text-[var(--warn)]",
  accent: "bg-[var(--accent-wash)] text-[var(--accent-ink)]",
  neutral: "bg-[var(--surface-2)] text-[var(--ink-2)]",
};

const HEIGHT = 160;
const PAD_LEFT = 30;
const PAD_BOTTOM = 22;
const PLOT_W = 100;
const VIEW_W = PAD_LEFT + PLOT_W;

/** Catmull-Rom → cubic bezier path through points. */
function smoothPath(pts: Array<[number, number]>): string {
  if (pts.length === 0) return "";
  if (pts.length === 1) return `M ${pts[0][0]} ${pts[0][1]}`;
  let d = `M ${pts[0][0]} ${pts[0][1]}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[Math.max(i - 1, 0)];
    const p1 = pts[i];
    const p2 = pts[i + 1];
    const p3 = pts[Math.min(i + 2, pts.length - 1)];
    const c1x = p1[0] + (p2[0] - p0[0]) / 6;
    const c1y = p1[1] + (p2[1] - p0[1]) / 6;
    const c2x = p2[0] - (p3[0] - p1[0]) / 6;
    const c2y = p2[1] - (p3[1] - p1[1]) / 6;
    d += ` C ${c1x.toFixed(2)} ${c1y.toFixed(2)}, ${c2x.toFixed(2)} ${c2y.toFixed(2)}, ${p2[0].toFixed(2)} ${p2[1].toFixed(2)}`;
  }
  return d;
}

function segmentedSmoothPath(
  values: Array<number | null>,
  xAt: (i: number) => number,
  yAt: (v: number) => number
): string {
  const segments: Array<Array<[number, number]>> = [];
  let current: Array<[number, number]> = [];
  values.forEach((v, i) => {
    if (v === null || v === undefined) {
      if (current.length > 0) {
        segments.push(current);
        current = [];
      }
      return;
    }
    const safe = typeof v === "number" && Number.isFinite(v) ? v : 0;
    current.push([xAt(i), yAt(safe)]);
  });
  if (current.length > 0) segments.push(current);
  return segments.map((seg) => smoothPath(seg)).filter(Boolean).join(" ");
}

export default function MetricLineChart({
  headline = "指标趋势",
  value = "0",
  delta,
  deltaTone = "flat",
  summaryBadges,
  ranges = [],
  defaultRange,
  labels = [],
  series = [],
  unit = "",
  emptyText = "暂无趋势数据",
  onRangeChange,
  className = "",
}: MetricLineChartProps) {
  const rangeList = ranges;
  const [range, setRange] = useState(
    rangeList.length > 0
      ? defaultRange && rangeList.includes(defaultRange)
        ? defaultRange
        : rangeList[0]
      : "",
  );
  const [hover, setHover] = useState<number | null>(null);

  const n = labels.length;
  const finiteValues = series.flatMap((s) =>
    s.values.filter((v): v is number => typeof v === "number" && Number.isFinite(v))
  );
  const rawMax = finiteValues.length > 0 ? Math.max(...finiteValues, 0) : 0;
  const max = rawMax > 0 ? rawMax : 2;
  const hasData = n > 0 && series.some((s) => s.values.some((v) => v !== null && v !== undefined));
  const plotH = HEIGHT - PAD_BOTTOM - 8;

  const xAt = (i: number) => PAD_LEFT + (n > 1 ? (PLOT_W * i) / (n - 1) : PLOT_W / 2);
  const yAt = (v: number) =>
    8 + plotH - ((typeof v === "number" && Number.isFinite(v) ? v : 0) / max) * plotH;

  const pickRange = (next: string) => {
    if (next === range || !rangeList.includes(next)) return;
    setRange(next);
    onRangeChange?.(next);
  };

  const deltaCls =
    deltaTone === "up"
      ? "bg-[var(--ok-wash)] text-[var(--ok)]"
      : deltaTone === "down"
        ? "bg-[var(--bad-wash)] text-[var(--bad)]"
        : "bg-[var(--surface-2)] text-[var(--ink-2)]";
  const deltaArrow = deltaTone === "up" ? "▲" : deltaTone === "down" ? "▼" : "—";

  return (
    <div
      data-metric-line-chart
      className={`flex flex-col rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-5 shadow-[var(--shadow)] ${className}`}
    >
      <div data-metric-line-header className="flex items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <p data-metric-line-title className="text-xs font-medium text-[var(--ink-2)]">{headline}</p>
          <p className="mt-0.5 flex flex-wrap items-center gap-2">
            <span data-metric-line-value className="font-mono-code tabular whitespace-nowrap text-2xl font-semibold text-[var(--ink)]">{value}</span>
            {delta ? (
              <span data-metric-line-delta className={`tabular whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-medium ${deltaCls}`}>
                {deltaArrow} {delta}
              </span>
            ) : null}
          </p>
        </div>
        {rangeList.length > 0 && (
          <div
            data-metric-line-ranges
            role="tablist"
            aria-label="时间范围"
            className="flex shrink-0 items-center gap-0.5 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-0.5"
          >
            {rangeList.map((r) => (
              <button
                key={r}
                type="button"
                role="tab"
                aria-selected={r === range}
                data-metric-line-range-option={r}
                onClick={() => pickRange(r)}
                className={`rounded-md px-2 py-1 text-[11px] font-medium transition-colors ${
                  r === range
                    ? "bg-[var(--surface)] text-[var(--ink)] shadow-xs font-semibold"
                    : "text-[var(--ink-2)] hover:text-[var(--ink)]"
                }`}
              >
                {r}
              </button>
            ))}
          </div>
        )}
      </div>

      {summaryBadges && summaryBadges.length > 0 ? (
        <div data-metric-line-badges className="mt-2 flex flex-wrap items-center gap-1.5">
          {summaryBadges.map((b) => (
            <span
              key={b.label}
              className={`font-mono-code tabular inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2 py-0.5 text-[10.5px] font-medium ${
                BADGE_TONE[b.tone || "neutral"]
              }`}
            >
              <span className="opacity-80">{b.label}</span>
              <span className="font-semibold">{b.value}</span>
            </span>
          ))}
        </div>
      ) : null}

      <div className="mt-auto pt-3">
        <div className="relative" style={{ height: HEIGHT }}>
        {!hasData ? (
          <div className="flex h-full items-center justify-center rounded-xl border border-dashed border-[var(--line)] text-xs text-[var(--ink-3)]">
            {emptyText}
          </div>
        ) : (
        <>
        <svg
          data-metric-line-svg
          width="100%"
          height={HEIGHT}
          viewBox={`0 0 ${VIEW_W} ${HEIGHT}`}
          preserveAspectRatio="none"
          role="img"
          aria-label={range ? `${headline} 折线图 (${range})` : `${headline} 折线图`}
        >
          {[0.25, 0.5, 0.75].map((f) => {
            const y = 8 + plotH * f;
            return (
              <line
                key={f}
                x1={PAD_LEFT}
                x2={VIEW_W}
                y1={y}
                y2={y}
                stroke="var(--line-2)"
                strokeOpacity={0.55}
                strokeDasharray="3 4"
                vectorEffect="non-scaling-stroke"
              />
            );
          })}

          {series.map((s) => (
            <path
              key={s.name}
              d={segmentedSmoothPath(s.values, xAt, yAt)}
              fill="none"
              stroke={s.color}
              strokeWidth={2}
              vectorEffect="non-scaling-stroke"
              strokeLinecap="round"
            />
          ))}

          {/* hover guides + markers (SVG shapes only; text stays in HTML overlay) */}
          {hover !== null && n > 0 ? (
            <g data-metric-line-hover-group>
              <line
                x1={xAt(hover)}
                x2={xAt(hover)}
                y1={8}
                y2={8 + plotH}
                stroke="var(--ink-3)"
                strokeOpacity={0.6}
                strokeDasharray="2 3"
                vectorEffect="non-scaling-stroke"
              />
              {series.map((s) => {
                const rawHover = s.values[hover];
                if (rawHover === null || rawHover === undefined) return null;
                const safeHover =
                  typeof rawHover === "number" && Number.isFinite(rawHover) ? rawHover : 0;
                return (
                  <circle
                    key={s.name}
                    cx={xAt(hover)}
                    cy={yAt(safeHover)}
                    r={3}
                    fill={s.color}
                    stroke="var(--surface)"
                    strokeWidth={1.5}
                    vectorEffect="non-scaling-stroke"
                  />
                );
              })}
            </g>
          ) : null}
        </svg>

        {/* hover column hit areas */}
        <div
          className="absolute inset-y-0"
          style={{ left: `${(PAD_LEFT / VIEW_W) * 100}%`, right: 0, display: "flex" }}
          onMouseLeave={() => setHover(null)}
        >
          {labels.map((label, i) => (
            <div
              key={label + i}
              data-metric-line-col={label}
              className="flex-1 cursor-crosshair"
              onMouseEnter={() => setHover(i)}
            />
          ))}
        </div>

        {/* text labels as HTML overlay so preserveAspectRatio never stretches them */}
        <div className="pointer-events-none absolute inset-0">
          {(() => {
            const seenTicks = new Set<number>();
            return [0, 0.5, 1].map((f) => {
              const y = 8 + plotH * f;
              const t = Math.round(max * (1 - f));
              if (seenTicks.has(t)) return null;
              seenTicks.add(t);
              return (
                <span
                  key={f}
                  data-metric-line-y-tick
                  className="tabular absolute -translate-y-1/2 text-[9px] leading-none text-[var(--ink-3)]"
                  style={{ top: `${(y / HEIGHT) * 100}%`, right: `${((PLOT_W + 6) / VIEW_W) * 100}%` }}
                >
                  {t}
                </span>
              );
            });
          })()}
          {labels.map((label, i) => {
            const every = Math.ceil(n / 7);
            if (!(n <= 7 || i % every === 0 || i === n - 1)) return null;
            return (
              <span
                key={`x-${label}-${i}`}
                className="tabular absolute -translate-x-1/2 text-[9px] leading-none text-[var(--ink-3)]"
                style={{ top: `${((HEIGHT - PAD_BOTTOM + 8) / HEIGHT) * 100}%`, left: `${(xAt(i) / VIEW_W) * 100}%` }}
              >
                {label}
              </span>
            );
          })}

          {/* hover tooltip */}
          {hover !== null && n > 0 && labels[hover] !== undefined ? (
            <div
              data-metric-line-tooltip
              className="absolute z-10 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1.5 shadow-[var(--shadow-lift)]"
              style={{
                top: 0,
                left: `${(xAt(hover) / VIEW_W) * 100}%`,
                transform: `translateX(${hover > n / 2 ? "-90%" : "-10%"})`,
              }}
            >
              <p className="text-[10px] font-medium text-[var(--ink-3)]">{labels[hover]}</p>
              {series.map((s) => (
                <p key={s.name} className="mt-0.5 flex items-center gap-1.5 whitespace-nowrap text-[11px]">
                  <span className="inline-block h-1.5 w-1.5 rounded-full" style={{ background: s.color }} />
                  <span className="text-[var(--ink-2)]">{s.name}</span>
                  <span className="font-mono-code tabular ml-auto font-medium text-[var(--ink)]">
                    {typeof s.values[hover] === "number" && Number.isFinite(s.values[hover])
                      ? `${s.values[hover]}${unit}`
                      : "—"}
                  </span>
                </p>
              ))}
            </div>
          ) : null}
        </div>
        </>
        )}
        </div>
      </div>

      {/* legend */}
      {series.length > 1 ? (
        <div data-metric-line-legend className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1">
          {series.map((s) => (
            <span key={s.name} className="flex items-center gap-1.5 text-[11px] text-[var(--ink-2)]">
              <span className="inline-block h-1.5 w-1.5 rounded-full" style={{ background: s.color }} />
              {s.name}
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
}
