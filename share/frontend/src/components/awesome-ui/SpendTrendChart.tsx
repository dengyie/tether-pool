// Source: awesome-ui v3.19.0 llms.txt #249
import React, { useState } from "react";

export interface SpendPoint {
  /** x label, e.g. a date like 2026-03-13 */
  label: string;
  value: number;
}

export interface SpendTrendChartProps {
  headline?: string;
  unit?: string;
  unitSuffix?: string;
  granularities?: string[];
  defaultGranularity?: string;
  /** data points per granularity; key must match one of granularities */
  points?: Record<string, SpendPoint[]>;
  /** deterministic max, otherwise derived from data */
  maxY?: number;
  yTicks?: number;
  /** optional cap on displayed points; omit to render all provided points */
  maxPoints?: number;
  emptyText?: string;
  onGranularityChange?: (granularity: string) => void;
  className?: string;
}

export default function SpendTrendChart({
  headline = "趋势分布",
  unit = "",
  unitSuffix = "",
  granularities,
  defaultGranularity,
  points = {},
  maxY,
  yTicks = 4,
  maxPoints,
  emptyText = "暂无记录",
  onGranularityChange,
  className = "",
}: SpendTrendChartProps) {
  const derivedGranularities = React.useMemo(() => {
    if (granularities && granularities.length > 0) return granularities;
    const keys = Object.keys(points);
    return keys.length > 0 ? keys : ["按日"];
  }, [granularities, points]);

  const [granularity, setGranularity] = useState(
    defaultGranularity && derivedGranularities.includes(defaultGranularity)
      ? defaultGranularity
      : derivedGranularities[0]
  );

  const activeKey = derivedGranularities.includes(granularity)
    ? granularity
    : derivedGranularities[0];
  const rawData = points[activeKey] ?? [];
  const data =
    typeof maxPoints === "number" && maxPoints > 0 && rawData.length > maxPoints
      ? rawData.slice(-maxPoints)
      : rawData;
  const total = data.reduce((acc, p) => acc + p.value, 0);
  const rawMax = maxY ?? Math.max(...data.map((p) => p.value), 0);
  const max = rawMax > 0 ? rawMax : 1;

  const height = 188;
  const padLeft = 36;
  const padBottom = 26;
  const plotW = 100;

  const ticks = Array.from({ length: yTicks + 1 }, (_, i) => (max / yTicks) * (yTicks - i));

  const switchGranularity = (next: string) => {
    if (next === activeKey || !derivedGranularities.includes(next)) return;
    setGranularity(next);
    onGranularityChange?.(next);
  };

  const formatTick = (t: number) => {
    if (t >= 10) return Math.round(t).toString();
    if (t >= 1) return t.toFixed(1).replace(/\.0$/, "");
    if (t > 0) return t.toFixed(2).replace(/0$/, "");
    return "0";
  };

  return (
    <div
      data-spend-trend-chart
      className={`rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-5 shadow-[var(--shadow)] ${className}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p data-spend-trend-title className="text-sm font-semibold text-[var(--ink)]">
          {headline}
        </p>
        {derivedGranularities.length > 1 && (
          <div
            data-spend-trend-granularity
            role="tablist"
            aria-label="统计粒度"
            className="flex items-center rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-0.5"
          >
            {derivedGranularities.map((g) => (
              <button
                key={g}
                type="button"
                role="tab"
                aria-selected={g === activeKey}
                data-spend-trend-granularity-option={g}
                onClick={() => switchGranularity(g)}
                className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition-colors ${
                  g === activeKey
                    ? "bg-[var(--surface)] text-[var(--ink)] shadow-xs font-semibold"
                    : "text-[var(--ink-2)] hover:text-[var(--ink)]"
                }`}
              >
                {g}
              </button>
            ))}
          </div>
        )}
      </div>

      <p data-spend-trend-total className="font-mono-code tabular mt-1.5 text-2xl font-semibold text-[var(--ink)]">
        {unit}
        {total.toFixed(2)}
        {unitSuffix ? (
          <span className="ml-1 text-sm font-medium text-[var(--ink-2)]">{unitSuffix}</span>
        ) : null}
        <span className="ml-2 font-sans text-xs font-normal text-[var(--ink-3)]">
          合计 · {activeKey}
        </span>
      </p>

      <div className="relative mt-4" style={{ height }}>
        <svg
          data-spend-trend-svg
          width="100%"
          height={height}
          viewBox={`0 0 ${padLeft + plotW} ${height}`}
          preserveAspectRatio="none"
          role="img"
          aria-label={`${headline} ${activeKey} 柱状图`}
        >
          {/* y axis grid */}
          {ticks.map((_, i) => {
            const y = 8 + ((height - padBottom - 16) * i) / yTicks;
            return (
              <line
                key={i}
                x1={padLeft}
                x2={padLeft + plotW}
                y1={y}
                y2={y}
                stroke="var(--line-2)"
                strokeOpacity={0.55}
                strokeDasharray="3 4"
                vectorEffect="non-scaling-stroke"
              />
            );
          })}

          {/* bars */}
          {data.map((p, i) => {
            const n = data.length;
            const slot = plotW / n;
            const bw = Math.min(Math.max(slot * 0.62, 0.35), 7.5);
            const x = padLeft + slot * i + (slot - bw) / 2;
            const h = Math.max((p.value / max) * (height - padBottom - 16), p.value > 0 ? 3 : 0);
            const y = height - padBottom - h;
            return (
              <rect
                key={`${p.label}-${i}`}
                data-spend-trend-bar={p.label}
                x={x}
                y={y}
                width={bw}
                height={h}
                rx={Math.min(1.5, bw / 2)}
                fill="var(--accent)"
                opacity={p.value > 0 ? 0.9 : 0.2}
              >
                <title>{`${p.label}: ${unit}${p.value.toFixed(2)}${unitSuffix}`}</title>
              </rect>
            );
          })}
        </svg>

        {data.length === 0 ? (
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center text-xs text-[var(--ink-3)]">
            {emptyText}
          </div>
        ) : null}

        {/* y/x tick labels as HTML overlay so preserveAspectRatio never stretches text */}
        <div className="pointer-events-none absolute inset-0">
          {ticks.map((t, i) => {
            const y = 8 + ((height - padBottom - 16) * i) / yTicks;
            return (
              <span
                key={`label-${i}`}
                className="tabular absolute left-0 w-7 -translate-y-1/2 text-right text-[10px] leading-none text-[var(--ink-3)]"
                style={{ top: `${(y / height) * 100}%` }}
              >
                {formatTick(t)}
              </span>
            );
          })}
          {data.map((p, i) => {
            const n = data.length;
            const step = Math.max(1, Math.ceil(n / 6));
            const isNearEnd = i !== n - 1 && n - 1 - i < Math.max(1, Math.floor(step / 2));
            const showLabel = n <= 8 || i === 0 || i === n - 1 || (i % step === 0 && !isNearEnd);
            if (!showLabel) return null;
            const slot = plotW / n;
            const midX = padLeft + slot * i + slot / 2;
            const shortLabel = p.label.length > 5 && /^\d{4}-/.test(p.label) ? p.label.slice(5) : p.label;
            return (
              <span
                key={`x-${p.label}-${i}`}
                className="tabular absolute -translate-x-1/2 whitespace-nowrap text-[10px] leading-none text-[var(--ink-3)]"
                style={{
                  top: `${((height - padBottom + 10) / height) * 100}%`,
                  left: `${(midX / (padLeft + plotW)) * 100}%`,
                }}
              >
                {shortLabel}
              </span>
            );
          })}
        </div>
      </div>
    </div>
  );
}

export { SpendTrendChart };
