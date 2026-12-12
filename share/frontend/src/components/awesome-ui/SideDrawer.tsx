// Source: awesome-ui v3.19.0 llms.txt #46
import React, { useEffect } from "react";
import { UiIcon } from "./UiIcon";

export interface SideDrawerProps {
  isOpen: boolean;
  title: string;
  description?: string;
  /** Which edge the panel slides in from. */
  side?: "left" | "right";
  size?: "sm" | "md" | "lg";
  onClose?: () => void;
  /** Optional sticky footer row. */
  footer?: React.ReactNode;
  children?: React.ReactNode;
  className?: string;
}

const SIZE_CLASS: Record<NonNullable<SideDrawerProps["size"]>, string> = {
  sm: "max-w-xs",
  md: "max-w-md",
  lg: "max-w-xl",
};

export const SideDrawer: React.FC<SideDrawerProps> = ({
  isOpen,
  title,
  description,
  side = "right",
  size = "md",
  onClose,
  footer,
  children,
  className = "",
}) => {
  useEffect(() => {
    if (!isOpen) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onClose?.();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  return (
    <div className={`fixed inset-0 z-50 flex ${className}`}>
      <div
        className="absolute inset-0 bg-black/40 backdrop-blur-[1px]"
        aria-hidden="true"
        onClick={() => onClose?.()}
      />
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={`relative z-10 flex h-full w-full ${SIZE_CLASS[size]} flex-col border-[var(--line)] bg-[var(--surface-opaque)] mc-glass-strong shadow-[var(--shadow-lift)] ${
          side === "right" ? "ml-auto border-l" : "mr-auto border-r"
        }`}
      >
        <header className="flex items-start gap-2 border-b border-[var(--line)] px-4 py-3">
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-sm font-semibold text-[var(--ink)]">{title}</h2>
            {description && (
              <p className="mt-0.5 text-[11px] leading-snug text-[var(--ink-2)]">{description}</p>
            )}
          </div>
          <button
            type="button"
            onClick={() => onClose?.()}
            aria-label="关闭抽屉"
            className="shrink-0 rounded-lg p-1 text-[var(--ink-3)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
          >
            <UiIcon name="x" size={14} />
          </button>
        </header>

        <div className="flex-1 overflow-y-auto px-4 py-3 text-xs leading-relaxed text-[var(--ink-2)]">
          {children}
        </div>

        {footer && (
          <footer className="border-t border-[var(--line)] px-4 py-3">{footer}</footer>
        )}
      </div>
    </div>
  );
};

export default SideDrawer;
