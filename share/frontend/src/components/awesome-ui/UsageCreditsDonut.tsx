// Source: awesome-ui v3.19.0 llms.txt #246
import React, { useState } from "react";

export interface CreditSlice {
  id: string;
  label: string;
  value: number;
  color?: string;
}

export interface UsageCreditsDonutProps {
  title?: string;
  unit?: string;
  /** summary line under the title */
  total?: number;
  /** optional caller-controlled center metric override when idle */
  centerLabel?: string;
  centerValue?: string;
  slices?: CreditSlice[];
  /** dropdown options */
  ranges?: string[];
  defaultRange?: string;
  onRangeChange?: (range: string) => void;
  className?: string;
}

const PALETTE = [
  "var(--accent)",
  "var(--ok)",
  "var(--warn)",
  "var(--bad)",
  "var(--accent-ink)",
  "var(--ink-3)",
];

const polar = (cx: number, cy: number, r: number, deg: number) => {
  const rad = ((deg - 90) * Math.PI) / 180;
  return [cx + r * Math.cos(rad), cy + r * Math.sin(rad)];
};

const donutArc = (cx: number, cy: number, rOuter: number, rInner: number, startDeg: number, endDeg: number) => {
  const [x1, y1] = polar(cx, cy, rOuter, startDeg);
  const [x2, y2] = polar(cx, cy, rOuter, endDeg);
  const [x3, y3] = polar(cx, cy, rInner, endDeg);
  const [x4, y4] = polar(cx, cy, rInner, startDeg);
  const large = endDeg - startDeg > 180 ? 1 : 0;
  return [
    `M ${x1} ${y1}`,
    `A ${rOuter} ${rOuter} 0 ${large} 1 ${x2} ${y2}`,
    `L ${x3} ${y3}`,
    `A ${rInner} ${rInner} 0 ${large} 0 ${x4} ${y4}`,
    "Z",
  ].join(" ");
};

export default function UsageCreditsDonut({
  title = "用量分布",
  unit = "GiB",
  total,
  centerLabel,
  centerValue,
  slices = [],
  ranges = [],
  defaultRange,
  onRangeChange,
  className = "",
}: UsageCreditsDonutProps) {
  const [range, setRange] = useState(defaultRange ?? ranges[0] ?? "");
  const [active, setActive] = useState<string | null>(null);

  const sum = total ?? slices.reduce((acc, s) => acc + s.value, 0);
  const colored = slices.map((s, i) => ({ ...s, color: s.color ?? PALETTE[i % PALETTE.length] }));
  const size = 160;
  const cx = size / 2;
  const cy = size / 2;
  const rOuter = 70;
  const rInner = 46;

  let angle = 0;
  const arcs = colored.map((s) => {
    const sweep = sum > 0 ? (s.value / sum) * 360 : 0;
    const start = angle;
    const end = angle + sweep;
    angle = end;
    return { ...s, path: donutArc(cx, cy, rOuter, rInner, start, Math.max(end - 0.6, start + 0.1)) };
  });

  const activeSlice = active ? colored.find((s) => s.id === active) : undefined;
  const centerMain = activeSlice
    ? sum > 0
      ? `${((activeSlice.value / sum) * 100).toFixed(0)}%`
      : "0%"
    : centerValue ?? (sum > 0 ? `${sum.toFixed(1)}` : "0");
  const centerSub = activeSlice
    ? `${activeSlice.value} ${unit}`
    : centerLabel ?? `总计 ${unit}`;

  return (
    <div
      data-usage-donut
      className={`rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-5 shadow-[var(--shadow)] ${className}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p data-usage-donut-title className="text-sm font-semibold text-[var(--ink)]">
          {title}
        </p>
        {ranges.length > 0 ? (
          <select
            data-usage-donut-range
            value={range}
            onChange={(e) => {
              setRange(e.target.value);
              onRangeChange?.(e.target.value);
            }}
            className="rounded-lg border border-[var(--line)] bg-[var(--paper)] px-2.5 py-1 text-[11px] text-[var(--ink-2)]"
          >
            {ranges.map((r) => (
              <option key={r} value={r}>
                {r}
              </option>
            ))}
          </select>
        ) : null}
      </div>
      <p data-usage-donut-total className="tabular mt-1 text-xs text-[var(--ink-2)]">
        总计 {sum.toFixed(2)} {unit}
      </p>

      <div className="mt-4 flex flex-wrap items-center gap-5">
        <svg
          data-usage-donut-chart
          width={size}
          height={size}
          viewBox={`0 0 ${size} ${size}`}
          role="img"
          aria-label={`${title} 环形图`}
          className="shrink-0"
        >
          {arcs.map((a) => (
            <path
              key={a.id}
              d={a.path}
              fill={a.color}
              opacity={active && active !== a.id ? 0.3 : 1}
              className="transition-opacity duration-150"
              onMouseEnter={() => setActive(a.id)}
              onMouseLeave={() => setActive(null)}
            />
          ))}
          {sum <= 0 ? (
            <circle
              cx={cx}
              cy={cy}
              r={(rOuter + rInner) / 2}
              fill="none"
              stroke="var(--surface-2)"
              strokeWidth={rOuter - rInner}
            />
          ) : null}
          <text
            x={cx}
            y={cy - 2}
            textAnchor="middle"
            className="tabular fill-[var(--ink)] text-base font-bold"
          >
            {centerMain}
          </text>
          <text
            x={cx}
            y={cy + 14}
            textAnchor="middle"
            className="tabular fill-[var(--ink-3)] text-[10px]"
          >
            {centerSub}
          </text>
        </svg>

        <ul data-usage-donut-legend className="min-w-[160px] flex-1 space-y-2">
          {colored.map((s) => (
            <li
              key={s.id}
              data-usage-donut-slice={s.id}
              onMouseEnter={() => setActive(s.id)}
              onMouseLeave={() => setActive(null)}
              className={`flex cursor-default items-center gap-2 rounded-md px-1.5 py-0.5 text-xs transition-colors ${
                active === s.id ? "bg-[var(--surface-2)]" : ""
              }`}
            >
              <span className="h-2.5 w-2.5 shrink-0 rounded-sm" style={{ backgroundColor: s.color }} />
              <span className="min-w-0 flex-1 truncate text-[var(--ink)]">{s.label}</span>
              <span className="font-mono-code tabular text-[11px] text-[var(--ink-2)]">{s.value}</span>
              <span className="tabular w-9 text-right text-[10px] text-[var(--ink-3)]">
                {sum > 0 ? `${((s.value / sum) * 100).toFixed(0)}%` : "—"}
              </span>
            </li>
          ))}
          {colored.length === 0 ? (
            <li data-usage-donut-empty className="text-xs text-[var(--ink-3)]">
              暂无用量记录
            </li>
          ) : null}
        </ul>
      </div>
    </div>
  );
}
