// Source: awesome-ui v3.19.0 llms.txt #89
import React from "react";

export interface HealthDonutSlice {
  label: string;
  value: number;
  tone: "indigo" | "amber" | "zinc" | "emerald" | "rose";
}

export interface HealthDonutStatsProps {
  cards: {
    title: string;
    caption?: string;
    slices: HealthDonutSlice[];
    action?: { label: string; onClick?: () => void };
  }[];
  className?: string;
}

const TONE_COLOR: Record<NonNullable<HealthDonutSlice["tone"]>, string> = {
  indigo: "var(--accent)",
  amber: "var(--warn)",
  zinc: "var(--ink-3)",
  emerald: "var(--ok)",
  rose: "var(--bad)",
};

const TONE_DOT: Record<NonNullable<HealthDonutSlice["tone"]>, string> = {
  indigo: "bg-[var(--accent)]",
  amber: "bg-[var(--warn)]",
  zinc: "bg-[var(--ink-3)]",
  emerald: "bg-[var(--ok)]",
  rose: "bg-[var(--bad)]",
};

const donutStyle = (slices: HealthDonutSlice[]): React.CSSProperties => {
  const total = slices.reduce((sum, slice) => sum + Math.max(0, slice.value), 0);
  if (total <= 0) {
    return { background: "conic-gradient(var(--surface-2) 0deg 360deg)" };
  }
  let cursor = 0;
  const stops: string[] = [];
  slices.forEach((slice) => {
    const start = (cursor / total) * 360;
    cursor += Math.max(0, slice.value);
    const end = (cursor / total) * 360;
    stops.push(`${TONE_COLOR[slice.tone]} ${start.toFixed(2)}deg ${end.toFixed(2)}deg`);
  });
  return { background: `conic-gradient(${stops.join(", ")})` };
};

export const HealthDonutStats: React.FC<HealthDonutStatsProps> = ({ cards, className = "" }) => {
  if (!cards.length) return null;
  return (
    <div
      data-health-donut-stats
      className={`grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3 ${className}`}
    >
      {cards.map((card, index) => {
        const total = card.slices.reduce((sum, slice) => sum + Math.max(0, slice.value), 0);
        const primary = card.slices.reduce(
          (best, slice) => (slice.value > best.value ? slice : best),
          card.slices[0] || { label: "", value: 0, tone: "indigo" as const }
        );
        const percent = total ? Math.round((primary.value / total) * 100) : 0;
        return (
          <div
            key={`${card.title}-${index}`}
            data-donut-card={index}
            className="flex flex-col gap-4 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-[var(--shadow)]"
          >
            <div className="flex items-center gap-4">
              <div className="relative h-16 w-16 shrink-0">
                <div className="h-16 w-16 rounded-full" style={donutStyle(card.slices)} />
                <div className="absolute inset-[10px] flex items-center justify-center rounded-full bg-[var(--surface-opaque)]">
                  <span
                    className="tabular text-sm font-semibold tracking-tight text-[var(--ink)]"
                    data-donut-center
                  >
                    {percent}%
                  </span>
                </div>
              </div>
              <div className="min-w-0 flex-1">
                <p className="truncate text-xs font-semibold text-[var(--ink)]">{card.title}</p>
                {card.caption ? (
                  <p className="mt-0.5 text-[10px] text-[var(--ink-3)]">{card.caption}</p>
                ) : null}
                <ul className="mt-2 space-y-1">
                  {card.slices.map((slice, sliceIndex) => {
                    const share = total ? Math.round((slice.value / total) * 100) : 0;
                    return (
                      <li
                        key={`${slice.label}-${sliceIndex}`}
                        className="flex items-center gap-1.5 text-[11px] text-[var(--ink-2)]"
                      >
                        <span className={`h-2 w-2 shrink-0 rounded-full ${TONE_DOT[slice.tone]}`} />
                        <span className="min-w-0 flex-1 truncate">{slice.label}</span>
                        <span className="tabular shrink-0 font-medium text-[var(--ink)]">
                          {slice.value} ({share}%)
                        </span>
                      </li>
                    );
                  })}
                </ul>
              </div>
            </div>
            {card.action ? (
              <button
                type="button"
                data-donut-action
                onClick={card.action.onClick}
                className="w-full rounded-xl border border-[var(--line-2)] bg-[var(--surface-2)]/70 px-3 py-1.5 text-xs font-medium text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
              >
                {card.action.label}
              </button>
            ) : null}
          </div>
        );
      })}
    </div>
  );
};

export default HealthDonutStats;
