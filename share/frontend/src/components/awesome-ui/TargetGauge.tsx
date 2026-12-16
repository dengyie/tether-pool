// Source: awesome-ui v3.19.0 llms.txt #88
import React from "react";

export interface TargetGaugeZone {
  /** Raw start of the zone on the 0–100 scale. */
  from: number;
  tone: "rose" | "amber" | "emerald";
}

export interface TargetGaugeProps {
  value: number;
  target: number;
  label?: string;
  valuePrefix?: string;
  valueSuffix?: string;
  zones?: TargetGaugeZone[];
  remainingLabel?: string;
  className?: string;
}

const ZONE_STROKE: Record<NonNullable<TargetGaugeZone["tone"]>, string> = {
  rose: "var(--bad)",
  amber: "var(--warn)",
  emerald: "var(--ok)",
};

const ZONE_BADGE: Record<NonNullable<TargetGaugeZone["tone"]>, string> = {
  rose: "bg-[var(--bad)] text-[var(--bad-fg)]",
  amber: "bg-[var(--warn)] text-[var(--warn-fg)]",
  emerald: "bg-[var(--ok)] text-[var(--ok-fg)]",
};

const VIEW_W = 160;
const VIEW_H = 92;
const CX = 80;
const CY = 78;
const RADIUS = 56;
const STROKE_W = 14;

const clampPct = (v: number): number => (Number.isFinite(v) ? Math.min(100, Math.max(0, v)) : 0);

const toArcPoint = (pct: number) => {
  const theta = Math.PI * (1 - clampPct(pct) / 100);
  return {
    x: CX + RADIUS * Math.cos(theta),
    y: CY - RADIUS * Math.sin(theta),
  };
};

const buildSemicircleArc = (fromPct: number, toPct: number): string => {
  const start = toArcPoint(fromPct);
  const end = toArcPoint(toPct);
  return `M ${start.x.toFixed(2)} ${start.y.toFixed(2)} A ${RADIUS} ${RADIUS} 0 0 1 ${end.x.toFixed(2)} ${end.y.toFixed(2)}`;
};

export const TargetGauge: React.FC<TargetGaugeProps> = ({
  value,
  target,
  label = "Progress",
  valuePrefix = "",
  valueSuffix = "",
  zones = [
    { from: 0, tone: "rose" },
    { from: 60, tone: "amber" },
    { from: 85, tone: "emerald" },
  ],
  remainingLabel,
  className = "",
}) => {
  const safeValue = Number.isFinite(value) ? value : 0;
  const safeTarget = Number.isFinite(target) && target > 0 ? target : 0;
  const rawPercent = safeTarget > 0 ? (safeValue / safeTarget) * 100 : 0;
  const clampedPercent = clampPct(rawPercent);
  const angle = (clampedPercent / 100) * 180 - 90;

  const sorted = [...zones].sort((a, b) => a.from - b.from);
  const segments = sorted.map((zone, index) => {
    const rawStart = clampPct(zone.from);
    const rawEnd = index + 1 < sorted.length ? clampPct(sorted[index + 1].from) : 100;
    const gapStart = index > 0 ? 0.5 : 0;
    const gapEnd = index + 1 < sorted.length ? 0.5 : 0;
    const start = rawEnd - rawStart > 1.5 ? rawStart + gapStart : rawStart;
    const end = rawEnd - rawStart > 1.5 ? rawEnd - gapEnd : rawEnd;
    return { ...zone, rawStart, start, end };
  });

  const currentTone =
    [...segments].reverse().find((zone) => clampedPercent >= zone.rawStart)?.tone || "rose";

  const needleTipY = CY - (RADIUS - 4);

  return (
    <div
      data-target-gauge
      role="img"
      aria-label={`${label}: ${valuePrefix}${safeValue}${valueSuffix} / ${valuePrefix}${safeTarget}${valueSuffix}`}
      className={`rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)] ${className}`}
    >
      <p className="text-xs font-semibold tracking-wide text-[var(--ink-2)]">{label}</p>
      <div className="mx-auto mt-2 flex w-full max-w-[176px] justify-center">
        <svg
          viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
          className="h-[92px] w-[160px] overflow-visible"
          aria-hidden="true"
        >
          <path
            d={buildSemicircleArc(0, 100)}
            fill="none"
            stroke="var(--surface-2)"
            strokeWidth={STROKE_W}
            strokeLinecap="round"
          />
          {segments.map((seg, index) =>
            seg.end > seg.start ? (
              <path
                key={`${seg.tone}-${index}`}
                d={buildSemicircleArc(seg.start, seg.end)}
                fill="none"
                stroke={ZONE_STROKE[seg.tone]}
                strokeWidth={STROKE_W}
                strokeLinecap="butt"
              />
            ) : null
          )}
          <g data-gauge-needle transform={`rotate(${angle.toFixed(1)} ${CX} ${CY})`}>
            <line
              x1={CX}
              y1={CY}
              x2={CX}
              y2={needleTipY}
              stroke="var(--ink)"
              strokeWidth={2.4}
              strokeLinecap="round"
            />
            <circle cx={CX} cy={needleTipY} r={3} fill="var(--ink)" />
          </g>
          <circle
            cx={CX}
            cy={CY}
            r={5.5}
            fill="var(--ink)"
            stroke="var(--surface-opaque)"
            strokeWidth={2}
          />
        </svg>
      </div>
      <div className="mt-1 flex items-center justify-between text-[11px] font-medium text-[var(--ink-3)]">
        <span className="tabular">
          {valuePrefix}0{valueSuffix}
        </span>
        <span
          className={`tabular rounded-full px-2.5 py-0.5 text-[11px] font-semibold ${ZONE_BADGE[currentTone]}`}
          data-gauge-value
        >
          {valuePrefix}
          {safeValue}
          {valueSuffix}
        </span>
        <span className="tabular">
          {valuePrefix}
          {safeTarget}
          {valueSuffix}
        </span>
      </div>
      {remainingLabel ? (
        <p className="mt-3 border-t border-[var(--line)] pt-2.5 text-xs text-[var(--ink-2)]">
          {remainingLabel}
        </p>
      ) : null}
      <span className="hidden" data-gauge-percent>
        {Math.round(clampedPercent)}%
      </span>
    </div>
  );
};

export default TargetGauge;
