// Source: awesome-ui v3.19.0 llms.txt #87
import React from "react";

export interface SegmentBreakdownItem {
  label: string;
  value: number;
  unit?: string;
  delta?: number;
  deltaUnit?: string;
  tone?: "indigo" | "emerald" | "amber" | "sky" | "rose" | "accent";
}

export interface SegmentBreakdownBarsProps {
  headline: string | number;
  headlineUnit?: string;
  caption?: string;
  items: SegmentBreakdownItem[];
  unit?: string;
  compact?: boolean;
  className?: string;
}

const TONE_BAR: Record<NonNullable<SegmentBreakdownItem["tone"]>, string> = {
  accent: "bg-[var(--accent)]",
  indigo: "bg-[var(--accent)]",
  emerald: "bg-[var(--ok)]",
  amber: "bg-[var(--warn)]",
  sky: "bg-[var(--accent)]/80",
  rose: "bg-[var(--bad)]",
};

export const SegmentBreakdownBars: React.FC<SegmentBreakdownBarsProps> = ({
  headline,
  headlineUnit = "%",
  caption,
  items,
  unit,
  compact = false,
  className = "",
}) => {
  const total = Math.round(items.reduce((sum, item) => sum + Math.max(0, item.value), 0) * 100) / 100 || 0;
  const max = Math.max(...items.map((item) => Math.max(0, item.value)), 0.0001);
  const hasAnyDelta = items.some((item) => item.delta !== undefined);

  return (
    <div
      data-segment-breakdown
      role="table"
      className={`rounded-2xl border border-[var(--line)] bg-[var(--surface)] ${compact ? "p-4" : "p-5"} shadow-[var(--shadow)] ${className}`}
    >
      <p className="tabular border-l-2 border-[var(--accent)] pl-2.5 text-2xl font-semibold tracking-tight text-[var(--ink)]">
        {headline}
        {headlineUnit ? (
          <span className="ml-1 text-sm font-medium text-[var(--ink-3)]">{headlineUnit}</span>
        ) : null}
      </p>
      {caption ? <p className="mt-1 pl-3 text-xs text-[var(--ink-2)]">{caption}</p> : null}
      <div className="mt-4 space-y-3">
        {items.map((item, index) => {
          const share = Math.max(0, item.value);
          const width = Math.min(100, Math.round((share / max) * 100));
          const tone = TONE_BAR[item.tone || "accent"];
          const rowGapClass = compact ? "gap-2" : "gap-2.5 sm:gap-3";
          const labelWidthClass = compact ? "w-20" : "w-20 sm:w-24";
          const countWidthClass = compact ? "w-12" : "w-14 sm:w-16";
          return (
            <div key={`${item.label}-${index}`} role="row" data-segment-index={index} className={`flex items-center ${rowGapClass}`}>
              <span className={`${labelWidthClass} shrink-0 truncate text-xs font-medium text-[var(--ink)]`}>
                {item.label}
              </span>
              <span className="relative h-2.5 min-w-[44px] flex-1 overflow-hidden rounded-full bg-[var(--surface-2)]">
                <span
                  data-segment-bar
                  className={`absolute inset-y-0 left-0 rounded-full transition-all duration-300 ${tone}`}
                  style={{ width: `${width}%` }}
                />
              </span>
              <span className={`tabular ${countWidthClass} shrink-0 whitespace-nowrap text-right text-xs font-semibold text-[var(--ink)]`}>
                {share}
                {item.unit ?? unit ?? ""}
              </span>
              {hasAnyDelta ? (
                item.delta !== undefined ? (
                  <span
                    className={`tabular w-16 shrink-0 text-right text-xs font-medium ${
                      item.delta > 0
                        ? "text-[var(--ok)]"
                        : item.delta < 0
                          ? "text-[var(--bad)]"
                          : "text-[var(--ink-3)]"
                    }`}
                  >
                    {item.delta > 0 ? "+" : ""}
                    {item.delta}
                    {item.deltaUnit ?? "pp"}
                  </span>
                ) : (
                  <span className="w-16 shrink-0" />
                )
              ) : null}
            </div>
          );
        })}
      </div>
      <p className="tabular mt-4 border-t border-[var(--line)] pt-3 text-[11px] text-[var(--ink-3)]">
        共 {total}
        {unit ?? ""} · {items.length} 类
      </p>
    </div>
  );
};

export default SegmentBreakdownBars;
