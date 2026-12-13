// Source: awesome-ui v3.19.0 llms.txt #39
import React, { useEffect, useState } from "react";
import { UiIcon } from "./UiIcon";

export interface ConfirmDialogProps {
  isOpen: boolean;
  title: string;
  description?: string;
  confirmText?: string;
  cancelText?: string;
  /** Visual + semantic weight of the action. */
  tone?: "danger" | "warning" | "default";
  /** When set, the user must type this exact text before confirming. */
  requireText?: string;
  loading?: boolean;
  onConfirm?: () => void;
  onCancel?: () => void;
  className?: string;
}

const TONE_META = {
  danger: {
    chip: "bg-[var(--bad-wash)] text-[var(--bad)]",
    button:
      "bg-[var(--bad)] text-white hover:opacity-90 focus-visible:ring-[var(--bad)]",
    icon: "alert-triangle" as const,
  },
  warning: {
    chip: "bg-[var(--warn-wash)] text-[var(--warn)]",
    button:
      "bg-[var(--warn)] text-white hover:opacity-90 focus-visible:ring-[var(--warn)]",
    icon: "alert-triangle" as const,
  },
  default: {
    chip: "bg-[var(--accent-wash)] text-[var(--accent-ink)]",
    button:
      "bg-[var(--accent)] text-[var(--accent-fg)] hover:bg-[var(--accent-hover)] focus-visible:ring-[var(--accent)]",
    icon: "info" as const,
  },
};

export const ConfirmDialog: React.FC<ConfirmDialogProps> = ({
  isOpen,
  title,
  description,
  confirmText = "确认",
  cancelText = "取消",
  tone = "default",
  requireText,
  loading = false,
  onConfirm,
  onCancel,
  className = "",
}) => {
  const [typed, setTyped] = useState("");

  // Reset the type-to-confirm input every time the dialog opens.
  useEffect(() => {
    if (isOpen) setTyped("");
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onCancel?.();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [isOpen, onCancel]);

  if (!isOpen) return null;

  const meta = TONE_META[tone] || TONE_META.default;
  const blocked = Boolean(requireText) && typed !== requireText;
  const canConfirm = !blocked && !loading;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={() => !loading && onCancel?.()}
    >
      <div
        className={`w-full max-w-sm rounded-2xl border border-[var(--line)] bg-[var(--surface-opaque)] mc-glass-strong p-5 shadow-[var(--shadow-lift)] ${className}`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start gap-3">
          <span className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-full ${meta.chip}`}>
            <UiIcon name={meta.icon} size={18} />
          </span>
          <div className="min-w-0 pt-0.5">
            <h2 className="text-sm font-semibold text-[var(--ink)]">{title}</h2>
            {description && (
              <p className="mt-1 text-xs leading-relaxed text-[var(--ink-2)]">{description}</p>
            )}
          </div>
        </div>

        {requireText && (
          <div className="mt-4">
            <label className="mb-1.5 block text-[11px] text-[var(--ink-2)]">
              请输入 <span className="font-mono-code font-semibold text-[var(--ink)]">{requireText}</span> 以确认
            </label>
            <input
              type="text"
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              placeholder={requireText}
              autoFocus
              className="font-mono-code w-full rounded-xl border border-[var(--line-2)] bg-[var(--paper)] px-3 py-1.5 text-xs text-[var(--ink)] placeholder:text-[var(--ink-3)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
            />
          </div>
        )}

        <div className="mt-5 flex justify-end gap-2">
          <button
            type="button"
            onClick={() => onCancel?.()}
            disabled={loading}
            className="rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3.5 py-1.5 text-xs font-medium text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)] disabled:opacity-50"
          >
            {cancelText}
          </button>
          <button
            type="button"
            onClick={() => canConfirm && onConfirm?.()}
            disabled={!canConfirm}
            className={`inline-flex items-center gap-1.5 rounded-xl px-3.5 py-1.5 text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 disabled:cursor-not-allowed disabled:opacity-50 ${meta.button}`}
          >
            {loading && <UiIcon name="loader" size={12} className="animate-spin" />}
            {confirmText}
          </button>
        </div>
      </div>
    </div>
  );
};

export default ConfirmDialog;
