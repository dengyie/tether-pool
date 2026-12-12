// Source: awesome-ui v3.19.0 llms.txt #37
import React from "react";
import { UiIcon } from "./UiIcon";

export interface OnboardingTask {
  id: string;
  title: string;
  description?: string;
  done: boolean;
  actionText?: string;
}

export interface OnboardingChecklistProps {
  tasks: OnboardingTask[];
  title?: string;
  onToggle?: (task: OnboardingTask) => void;
  onTaskAction?: (task: OnboardingTask) => void;
  className?: string;
}

export const OnboardingChecklist: React.FC<OnboardingChecklistProps> = ({
  tasks,
  title = "快速开始",
  onToggle,
  onTaskAction,
  className = "",
}) => {
  const doneCount = tasks.filter((task) => task.done).length;
  const total = tasks.length;
  const percent = total === 0 ? 0 : Math.round((doneCount / total) * 100);
  const allDone = total > 0 && doneCount === total;

  return (
    <div
      className={`rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass-card shadow-[var(--shadow)] ${className}`}
    >
      <div className="border-b border-[var(--line)] px-4 py-3.5">
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold text-[var(--ink)]">{title}</span>
          <span className="tabular ml-auto text-[11px] text-[var(--ink-3)]">
            已完成 {doneCount} / {total} 项
          </span>
        </div>

        <div className="mt-2.5 h-1.5 overflow-hidden rounded-full bg-[var(--surface-2)]">
          <div
            className="h-full rounded-full bg-[var(--accent)] transition-all duration-300"
            style={{ width: `${percent}%` }}
          />
        </div>

        <div className="mt-2 flex items-center gap-1.5 text-[11px] text-[var(--ink-2)]">
          {allDone ? (
            <>
              <UiIcon name="check-circle" size={13} className="text-[var(--ok)]" />
              <span className="font-medium text-[var(--ok)]">全部配置已就绪</span>
            </>
          ) : (
            <span>
              已完成 {percent}% · 剩余 {total - doneCount} 项
            </span>
          )}
        </div>
      </div>

      <ul className="divide-y divide-[var(--line)]">
        {tasks.map((task) => (
          <li key={task.id} className="flex items-start gap-3 px-4 py-3">
            <button
              type="button"
              onClick={() => onToggle?.(task)}
              aria-pressed={task.done}
              aria-label={task.done ? `将 ${task.title} 标为未完成` : `将 ${task.title} 标为已完成`}
              className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded-full border transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] ${
                task.done
                  ? "border-[var(--accent)] bg-[var(--accent)] text-[var(--accent-fg)]"
                  : "border-[var(--line-2)] text-transparent hover:border-[var(--accent)]"
              }`}
            >
              <UiIcon name="check" size={10} />
            </button>

            <div className="min-w-0 flex-1">
              <div
                className={`text-xs font-medium ${
                  task.done ? "text-[var(--ink-3)] line-through" : "text-[var(--ink)]"
                }`}
              >
                {task.title}
              </div>
              {task.description && (
                <div className="mt-0.5 text-[11px] leading-relaxed text-[var(--ink-2)]">
                  {task.description}
                </div>
              )}
            </div>

            {!task.done && task.actionText && (
              <button
                type="button"
                onClick={() => onTaskAction?.(task)}
                className="shrink-0 rounded-md px-2 py-0.5 text-[11px] font-semibold text-[var(--accent-ink)] transition-colors hover:bg-[var(--accent-wash)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
              >
                {task.actionText}
              </button>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
};

export default OnboardingChecklist;
