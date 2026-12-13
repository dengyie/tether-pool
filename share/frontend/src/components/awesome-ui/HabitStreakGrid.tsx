// Source: awesome-ui v3.19.0 llms.txt #276
import React from "react";
import { UiIcon } from "./UiIcon";

export interface HabitCell {
  /** ISO date used as the stable cell key, e.g. "2026-11-30". */
  date: string;
  /** 0 = none, 4 = strongest activity. */
  level: number;
  note?: string;
  /** True for calendar-alignment padding slots outside the active window. */
  placeholder?: boolean;
}

export interface HabitStreakGridProps {
  /** Ordered cells; each group of 7 renders as one column (Mon→Sun). */
  cells: HabitCell[];
  label?: string;
  /** Current consecutive-day streak, shown as a badge when > 0. */
  streak?: number;
  /** Personal best, shown in the footer when provided. */
  best?: number;
  /** Explicit reporting window length in days (excluding Monday-padding cells). */
  windowDays?: number;
  /** Explicit active day count override. */
  activeDays?: number;
  weekdays?: string[];
  legend?: boolean;
  className?: string;
  onCellClick?: (cell: HabitCell) => void;
}

const LEVEL_CLASS = [
  "bg-[var(--surface-2)]",
  "bg-orange-200 dark:bg-orange-950",
  "bg-orange-400 dark:bg-orange-800",
  "bg-orange-600 dark:bg-orange-600",
  "bg-orange-800 dark:bg-orange-400",
];

const clampLevel = (level: number): number =>
  Math.max(0, Math.min(4, Math.round(Number.isFinite(level) ? level : 0)));

/**
 * HabitStreakGrid - 7行热力格子墙，支持连续活跃徽章、图例与悬浮提示。
 */
export const HabitStreakGrid: React.FC<HabitStreakGridProps> = ({
  cells,
  label = "活跃日历",
  streak,
  best,
  windowDays,
  activeDays,
  weekdays = ["一", "", "三", "", "五", "", "日"],
  legend = true,
  className = "",
  onCellClick,
}) => {
  if (!cells.length) return null;

  const activeCount =
    typeof activeDays === "number"
      ? activeDays
      : cells.filter((c) => !c.placeholder && clampLevel(c.level) > 0).length;
  const summaryText =
    typeof windowDays === "number"
      ? `统计窗口 ${windowDays} 天 · 活跃 ${activeCount} 天`
      : `活跃 ${activeCount} 天`;

  return (
    <section
      data-habit-grid
      className={`rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-5 shadow-[var(--shadow)] ${className}`}
    >
      <header className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 data-habit-label className="text-sm font-semibold tracking-tight text-[var(--ink)]">
            {label}
          </h3>
          <p data-habit-summary className="tabular text-[11px] text-[var(--ink-3)]">
            {summaryText}
          </p>
        </div>
        {typeof streak === "number" && streak > 0 ? (
          <span
            data-habit-streak={streak}
            className="tabular inline-flex items-center gap-1 rounded-full bg-[var(--accent-wash)] px-2.5 py-1 text-[11px] font-semibold text-[var(--accent-ink)]"
          >
            <UiIcon name="zap" size={12} />
            连续 {streak} 天
          </span>
        ) : null}
      </header>

      <div className="mt-3.5 flex gap-2 overflow-x-auto pb-1">
        <div
          aria-hidden="true"
          className="grid shrink-0 gap-[3px] pt-0 text-[9px] leading-[12px] text-[var(--ink-3)]"
          style={{ gridTemplateRows: "repeat(7, 12px)" }}
        >
          {weekdays.map((day, index) => (
            <span key={`${day}-${index}`} className="h-3">
              {day}
            </span>
          ))}
        </div>

        <div
          data-habit-cells
          className="grid gap-[3px]"
          style={{ gridTemplateRows: "repeat(7, minmax(12px, 1fr))", gridAutoFlow: "column" }}
        >
          {cells.map((cell) => {
            if (cell.placeholder) {
              return (
                <span
                  key={cell.date}
                  aria-hidden="true"
                  className="h-3.5 w-3.5 rounded-[3px] bg-transparent sm:h-3 sm:w-3"
                />
              );
            }
            const level = clampLevel(cell.level);
            const tip = `${cell.date} · 活跃度 ${level}/4${cell.note ? ` · ${cell.note}` : ""}`;
            return (
              <button
                key={cell.date}
                type="button"
                data-habit-cell={cell.date}
                data-habit-level={level}
                title={tip}
                aria-label={tip}
                onClick={() => onCellClick?.(cell)}
                className={`h-3.5 w-3.5 rounded-[3px] sm:h-3 sm:w-3 ${LEVEL_CLASS[level]} transition-transform hover:scale-125 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]`}
              />
            );
          })}
        </div>
      </div>

      <footer className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t border-[var(--line)] pt-2.5">
        {legend ? (
          <span
            data-habit-legend
            className="inline-flex items-center gap-1 text-[10px] text-[var(--ink-3)]"
          >
            少
            {LEVEL_CLASS.map((tone, index) => (
              <span key={index} aria-hidden="true" className={`h-2.5 w-2.5 rounded-[2px] ${tone}`} />
            ))}
            多
          </span>
        ) : (
          <span />
        )}
        {typeof best === "number" ? (
          <span data-habit-best className="tabular text-[10px] text-[var(--ink-3)]">
            最高连续 {best} 天
          </span>
        ) : null}
      </footer>
    </section>
  );
};

export default HabitStreakGrid;
