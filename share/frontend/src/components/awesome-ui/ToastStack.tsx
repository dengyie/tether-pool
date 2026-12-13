// Source: awesome-ui v3.19.0 llms.txt #21
import React, { useEffect, useRef, useState } from "react";
import { UiIcon, UiIconName } from "./UiIcon";

export interface ToastItem {
  id: string | number;
  message: string;
  type?: "success" | "error" | "warning" | "info";
}

export interface ToastStackProps {
  toasts: ToastItem[];
  onDismiss?: (id: string | number) => void;
  duration?: number;
  className?: string;
}

const TYPE_META: Record<string, { icon: UiIconName; color: string; bar: string }> = {
  success: { icon: "check-circle", color: "text-[var(--ok)]", bar: "bg-[var(--ok)]" },
  error: { icon: "circle-x", color: "text-[var(--bad)]", bar: "bg-[var(--bad)]" },
  warning: { icon: "alert-triangle", color: "text-[var(--warn)]", bar: "bg-[var(--warn)]" },
  info: { icon: "sparkles", color: "text-[var(--accent)]", bar: "bg-[var(--accent)]" },
};

const ToastCard: React.FC<{
  toast: ToastItem;
  duration: number;
  onDismiss?: (id: string | number) => void;
}> = ({ toast, duration, onDismiss }) => {
  const onDismissRef = useRef(onDismiss);
  onDismissRef.current = onDismiss;
  // 100 → 0 over `duration` ms; paused while hovering. duration <= 0 = sticky.
  const [remaining, setRemaining] = useState(duration > 0 ? 100 : 0);
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    if (duration <= 0) return;
    if (paused) return;
    const started = Date.now();
    const remainingPct = remaining;
    const total = (duration * remainingPct) / 100;
    if (total <= 0) return;
    const timer = setTimeout(() => {
      setRemaining(0);
      onDismissRef.current?.(toast.id);
    }, total);
    const raf = setInterval(() => {
      const left = Math.max(0, 100 - ((Date.now() - started) / total) * remainingPct);
      setRemaining(left);
    }, 100);
    return () => {
      clearTimeout(timer);
      clearInterval(raf);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [toast.id, duration, paused]);

  const meta = TYPE_META[toast.type || "info"] || TYPE_META.info;

  return (
    <div
      className="relative flex items-center gap-2.5 overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface-opaque)] mc-glass-strong px-3.5 py-2.5 text-sm text-[var(--ink)] shadow-[var(--shadow-lift)] animate-in slide-in-from-right fade-in duration-200"
      role="alert"
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
    >
      <UiIcon name={meta.icon} size={16} className={`${meta.color} shrink-0`} />
      <span className="min-w-0 flex-1 text-xs font-medium">{toast.message}</span>
      <button
        type="button"
        onClick={() => onDismiss?.(toast.id)}
        className="shrink-0 text-[var(--ink-3)] transition-colors hover:text-[var(--ink)]"
        aria-label="关闭通知"
      >
        <UiIcon name="x" size={14} />
      </button>
      {duration > 0 && (
        <span
          aria-hidden="true"
          className={`absolute bottom-0 left-0 h-0.5 ${meta.bar} transition-[width] duration-100 ease-linear`}
          style={{ width: `${remaining}%` }}
        />
      )}
    </div>
  );
};

export const ToastStack: React.FC<ToastStackProps> = ({
  toasts = [],
  onDismiss,
  duration = 4000,
  className = "",
}) => {
  if (toasts.length === 0) return null;
  return (
    <div
      className={`fixed bottom-20 right-4 z-50 flex flex-col gap-2 w-80 max-w-[calc(100vw-2rem)] sm:bottom-5 ${className}`}
      aria-live="polite"
    >
      {toasts.map((t) => (
        <ToastCard key={t.id} toast={t} duration={duration} onDismiss={onDismiss} />
      ))}
    </div>
  );
};
export default ToastStack;
