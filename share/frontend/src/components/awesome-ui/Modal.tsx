// Source: awesome-ui v3.19.0 llms.txt #71
import React, { useEffect, useRef } from "react";
import { UiIcon } from "./UiIcon";

export interface ModalProps {
  open: boolean;
  title: string;
  description?: string;
  /** Close on backdrop click / Escape. Defaults to true. */
  dismissible?: boolean;
  /** Close button in the header. Defaults to true. */
  showClose?: boolean;
  /** Footer actions; rendered right-aligned. */
  footer?: React.ReactNode;
  onClose?: () => void;
  children?: React.ReactNode;
  className?: string;
}

export const Modal: React.FC<ModalProps> = ({
  open,
  title,
  description,
  dismissible = true,
  showClose = true,
  footer,
  onClose,
  children,
  className = "",
}) => {
  const panelRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && dismissible) onClose?.();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, dismissible, onClose]);

  if (!open) return null;

  return (
    <div
      className={`fixed inset-0 z-50 flex items-center justify-center p-4 ${className}`}
      onMouseDown={(event) => {
        if (dismissible && panelRef.current && !panelRef.current.contains(event.target as Node)) onClose?.();
      }}
    >
      <div aria-hidden="true" className="absolute inset-0 bg-black/45 backdrop-blur-[2px]" />
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className="relative w-full max-w-md overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface-opaque)] mc-glass-strong shadow-[var(--shadow-lift)]"
      >
        <div className="flex items-start justify-between gap-3 px-5 pt-4">
          <div className="min-w-0">
            <h2 className="text-sm font-semibold text-[var(--ink)]">{title}</h2>
            {description && (
              <p className="mt-1 text-xs leading-relaxed text-[var(--ink-2)]">{description}</p>
            )}
          </div>
          {showClose && (
            <button
              type="button"
              aria-label="关闭"
              onClick={onClose}
              className="shrink-0 rounded-lg p-1 text-[var(--ink-3)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
            >
              <UiIcon name="x" size={14} />
            </button>
          )}
        </div>
        {children && <div className="px-5 py-4 text-xs text-[var(--ink-2)]">{children}</div>}
        {footer && (
          <div className="flex items-center justify-end gap-2 border-t border-[var(--line)] bg-[var(--surface-2)]/50 px-5 py-3">
            {footer}
          </div>
        )}
      </div>
    </div>
  );
};

export default Modal;
