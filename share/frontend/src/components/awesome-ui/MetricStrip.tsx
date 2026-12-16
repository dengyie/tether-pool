// Source: awesome-ui v3.19.0 llms.txt #77
import React from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export interface MetricStripItem {
  label: string;
  value: string | number;
  delta?: number;
  deltaLabel?: string;
  icon?: UiIconName;
}

export interface MetricStripProps {
  metrics: MetricStripItem[];
  activeIndex?: number;
  onMetricClick?: (index: number, metric: MetricStripItem) => void;
  className?: string;
}

const toneOf = (delta: number | undefined) => {
  if (delta === undefined) return "text-[var(--ink-3)]";
  return delta > 0 ? "text-[var(--ok)]" : delta < 0 ? "text-[var(--bad)]" : "text-[var(--ink-3)]";
};

export const MetricStrip: React.FC<MetricStripProps> = ({
  metrics,
  activeIndex,
  onMetricClick,
  className = "",
}) => {
  if (!metrics.length) return null;
  return (
    <div
      role="group"
      data-metric-strip
      className={`flex flex-wrap items-stretch divide-x divide-[var(--line)] overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)] ${className}`}
    >
      {metrics.map((metric, index) => {
        const active = index === activeIndex;
        const deltaTone = toneOf(metric.delta);
        const deltaIcon = metric.delta === undefined ? null : metric.delta > 0 ? "trending-up" : metric.delta < 0 ? "trending-down" : "minus";
        return (
          <div
            key={`${metric.label}-${index}`}
            role="button"
            tabIndex={0}
            data-metric-index={index}
            aria-current={active ? "true" : undefined}
            onClick={() => onMetricClick?.(index, metric)}
            onKeyDown={(event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                onMetricClick?.(index, metric);
              }
            }}
            className={`group flex min-w-[140px] flex-1 cursor-pointer flex-col gap-0.5 px-4 py-3.5 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent)] ${
              active ? "bg-[var(--accent-wash)]/70" : "hover:bg-[var(--surface-2)]/50"
            }`}
          >
            <span className="flex items-center gap-1.5 text-[11px] font-semibold tracking-wide text-[var(--ink-3)]">
              {metric.icon ? <UiIcon name={metric.icon} size={12} className="text-[var(--accent)]" /> : null}
              {metric.label}
            </span>
            <span className="flex items-baseline gap-2">
              <span className="tabular whitespace-nowrap text-xl font-semibold tracking-tight text-[var(--ink)]">{metric.value}</span>
              {metric.delta !== undefined ? (
                <span className={`tabular flex items-center gap-0.5 text-[10px] font-medium ${deltaTone}`}>
                  {deltaIcon ? <UiIcon name={deltaIcon} size={11} /> : null}
                  {metric.delta > 0 ? "+" : ""}
                  {metric.delta}
                  {metric.deltaLabel ? ` ${metric.deltaLabel}` : "%"}
                </span>
              ) : metric.deltaLabel ? (
                <span className="text-[10px] font-medium text-[var(--ink-3)]">{metric.deltaLabel}</span>
              ) : null}
            </span>
          </div>
        );
      })}
    </div>
  );
};

export default MetricStrip;
