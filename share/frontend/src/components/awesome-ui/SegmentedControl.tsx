// Source: awesome-ui v3.19.0 llms.txt #265
import React from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export interface SegmentOption {
  value: string;
  label: string;
  /** Optional UiIcon name rendered before the label. */
  icon?: UiIconName;
  /** Optional count chip rendered after the label. */
  badge?: string | number;
  /** Optional extra attributes forwarded to the segment button element. */
  buttonProps?: Record<string, string | undefined>;
}

export interface SegmentedControlProps {
  options: SegmentOption[];
  value?: string;
  onChange?: (value: string) => void;
  /** `pill` (default) docks a sliding thumb into a grey track; `underline` uses a bottom border indicator. */
  variant?: "pill" | "underline";
  size?: "sm" | "md";
  disabled?: boolean;
  fullWidth?: boolean;
  ariaLabel?: string;
  className?: string;
}

const useIsomorphicLayoutEffect =
  typeof window !== "undefined" ? React.useLayoutEffect : React.useEffect;

export const SegmentedControl: React.FC<SegmentedControlProps> = ({
  options,
  value,
  onChange,
  variant = "pill",
  size = "md",
  disabled = false,
  fullWidth = false,
  ariaLabel = "选项",
  className = "",
}) => {
  const current = value ?? options[0]?.value ?? "";
  const activeIndex = Math.max(
    0,
    options.findIndex((option) => option.value === current)
  );
  const segmentCount = options.length;
  const pad = size === "sm" ? "px-2.5" : "px-3.5";
  const height = size === "sm" ? "h-7" : "h-8";
  const trackRef = React.useRef<HTMLDivElement | null>(null);
  const btnRefs = React.useRef<Array<HTMLButtonElement | null>>([]);
  const [thumbRect, setThumbRect] = React.useState<{ left: number; width: number } | null>(null);

  const measureThumb = React.useCallback(() => {
    if (variant !== "pill") return;
    const btn = btnRefs.current[activeIndex];
    if (btn && btn.offsetWidth > 0) {
      setThumbRect({ left: btn.offsetLeft, width: btn.offsetWidth });
    } else {
      setThumbRect(null);
    }
  }, [activeIndex, variant]);

  useIsomorphicLayoutEffect(() => {
    measureThumb();
  }, [measureThumb, options, size, fullWidth]);

  React.useEffect(() => {
    if (variant !== "pill" || typeof ResizeObserver === "undefined") return;
    const el = trackRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => measureThumb());
    ro.observe(el);
    return () => ro.disconnect();
  }, [measureThumb, variant]);

  if (variant === "underline") {
    return (
      <div
        data-segmented-control={variant}
        role="radiogroup"
        aria-label={ariaLabel}
        className={`inline-flex items-stretch border-b border-[var(--line)] ${className}`}
      >
        {options.map((option) => {
          const active = option.value === current;
          return (
            <button
              key={option.value}
              type="button"
              role="radio"
              aria-checked={active ? "true" : "false"}
              data-segment={option.value}
              data-segment-active={active ? "true" : "false"}
              {...option.buttonProps}
              disabled={disabled}
              onClick={() => !disabled && onChange?.(option.value)}
              className={`inline-flex items-center gap-1.5 whitespace-nowrap border-b-2 px-3 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent)] ${
                active
                  ? "border-[var(--accent)] font-semibold text-[var(--ink)]"
                  : "border-transparent text-[var(--ink-2)] hover:text-[var(--ink)]"
              } ${disabled ? "cursor-not-allowed opacity-50" : ""}`}
            >
              {option.icon && <UiIcon name={option.icon} size={14} />}
              {option.label}
              {option.badge !== undefined && (
                <span
                  className={`font-mono-code rounded-full px-1.5 py-px text-[10px] ${
                    active
                      ? "bg-[var(--accent-wash)] text-[var(--accent-ink)]"
                      : "bg-[var(--surface-2)] text-[var(--ink-3)]"
                  }`}
                >
                  {option.badge}
                </span>
              )}
            </button>
          );
        })}
      </div>
    );
  }

  return (
    <div
      ref={trackRef}
      data-segmented-control={variant}
      role="radiogroup"
      aria-label={ariaLabel}
      className={`relative inline-flex rounded-full border border-[var(--line)] bg-[var(--surface-2)] p-0.5 ${fullWidth ? "flex w-full" : ""} ${className}`}
    >
      {segmentCount > 0 && (
        <span
          data-segment-thumb
          aria-hidden="true"
          className="absolute inset-y-0.5 rounded-full bg-[var(--surface)] shadow-xs transition-[left,width] duration-200"
          style={
            thumbRect
              ? { left: `${thumbRect.left}px`, width: `${thumbRect.width}px` }
              : {
                  left: `calc(${(activeIndex / segmentCount) * 100}% + 2px)`,
                  width: `calc(${100 / segmentCount}% - 4px)`,
                }
          }
        />
      )}
      {options.map((option, index) => {
        const active = option.value === current;
        return (
          <button
            key={option.value}
            ref={(node) => {
              btnRefs.current[index] = node;
            }}
            type="button"
            role="radio"
            aria-checked={active ? "true" : "false"}
            data-segment={option.value}
            data-segment-active={active ? "true" : "false"}
            {...option.buttonProps}
            disabled={disabled}
            onClick={() => !disabled && onChange?.(option.value)}
            className={`relative z-[1] flex ${fullWidth ? "flex-1" : "shrink-0"} items-center justify-center gap-1.5 whitespace-nowrap rounded-full text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent)] ${
              active
                ? "font-semibold text-[var(--ink)]"
                : "text-[var(--ink-2)] hover:text-[var(--ink)]"
            } ${height} ${pad} ${disabled ? "cursor-not-allowed opacity-50" : ""}`}
          >
            {option.icon && <UiIcon name={option.icon} size={14} />}
            {option.label}
            {option.badge !== undefined && (
              <span
                className={`font-mono-code rounded-full px-1.5 py-px text-[10px] ${
                  active
                    ? "bg-[var(--accent-wash)] text-[var(--accent-ink)]"
                    : "bg-[var(--surface)]/70 text-[var(--ink-3)]"
                }`}
              >
                {option.badge}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
};

export default SegmentedControl;
