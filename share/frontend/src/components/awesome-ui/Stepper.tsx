// Source: awesome-ui v3.19.0 llms.txt #68
import React from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export type StepperStatus = "complete" | "current" | "upcoming" | "error";

export interface StepperStep {
  id: string;
  label: string;
  description?: string;
  status?: StepperStatus;
}

export interface StepperProps {
  steps: StepperStep[];
  /** 1-based index of the current step; steps before it render complete unless status overrides. */
  current?: number;
  onStepClick?: (step: StepperStep, index: number) => void;
  className?: string;
}

const statusFor = (step: StepperStep, index: number, current: number): StepperStatus =>
  step.status ?? (index + 1 < current ? "complete" : index + 1 === current ? "current" : "upcoming");

const CIRCLE: Record<StepperStatus, { cls: string; icon?: UiIconName }> = {
  complete: { cls: "bg-[var(--accent)] text-[var(--accent-fg)]", icon: "check" },
  current: { cls: "border-2 border-[var(--accent)] bg-[var(--accent-wash)] text-[var(--accent-ink)]" },
  upcoming: { cls: "border border-[var(--line-2)] bg-[var(--surface)] text-[var(--ink-3)]" },
  error: { cls: "bg-[var(--bad)] text-white", icon: "x" },
};

export const Stepper: React.FC<StepperProps> = ({ steps, current = 1, onStepClick, className = "" }) => {
  return (
    <ol className={`flex items-start ${className}`}>
      {steps.map((step, index) => {
        const status = statusFor(step, index, current);
        const styles = CIRCLE[status];
        const last = index === steps.length - 1;
        const clickable = Boolean(onStepClick && status !== "upcoming");
        return (
          <li key={step.id} className={`flex min-w-0 ${last ? "flex-none" : "flex-1"}`}>
            <div className="flex flex-col items-center gap-1.5 text-center">
              <button
                type="button"
                disabled={!clickable}
                onClick={() => clickable && onStepClick?.(step, index)}
                aria-current={status === "current" ? "step" : undefined}
                className={`tabular flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] disabled:cursor-default ${styles.cls}`}
              >
                {styles.icon ? <UiIcon name={styles.icon} size={12} /> : index + 1}
              </button>
              <div className="max-w-32">
                <p
                  className={`text-xs font-semibold leading-tight ${
                    status === "upcoming" ? "text-[var(--ink-3)]" : "text-[var(--ink)]"
                  }`}
                >
                  {step.label}
                </p>
                {step.description && (
                  <p className="mt-0.5 text-[11px] leading-snug text-[var(--ink-2)]">{step.description}</p>
                )}
              </div>
            </div>
            {!last && (
              <span
                aria-hidden="true"
                className={`mx-2 mt-3.5 h-0.5 flex-1 rounded ${
                  status === "complete" ? "bg-[var(--accent)]" : "bg-[var(--line)]"
                }`}
              />
            )}
          </li>
        );
      })}
    </ol>
  );
};

export default Stepper;
