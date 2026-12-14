// Source: awesome-ui v3.19.0 llms.txt #56
import React from "react";

export interface ToggleSwitchProps {
  checked: boolean;
  onChange?: (checked: boolean) => void;
  label?: string;
  description?: string;
  disabled?: boolean;
  size?: "sm" | "md";
  className?: string;
}

export const ToggleSwitch: React.FC<ToggleSwitchProps> = ({
  checked,
  onChange,
  label,
  description,
  disabled = false,
  size = "md",
  className = "",
}) => {
  const track = size === "sm" ? "h-4 w-8" : "h-5 w-9";
  const knob = size === "sm" ? "h-3 w-3" : "h-4 w-4";
  const shift = size === "sm" ? "translate-x-4" : "translate-x-4";

  const control = (
    <button
      type="button"
      role="switch"
      aria-checked={checked ? "true" : "false"}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange?.(!checked)}
      className={`relative inline-flex shrink-0 items-center rounded-full transition-colors duration-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--paper)] disabled:cursor-not-allowed disabled:opacity-40 ${
        checked ? "bg-[var(--accent)]" : "bg-[var(--line-2)]"
      } ${track}`}
    >
      <span
        className={`inline-block transform rounded-full bg-white shadow transition-transform duration-200 ${
          checked ? shift : "translate-x-0.5"
        } ${knob}`}
      />
    </button>
  );

  if (!label && !description) {
    return <span className={`inline-flex ${className}`}>{control}</span>;
  }

  return (
    <label className={`flex cursor-pointer items-start gap-2.5 ${disabled ? "cursor-not-allowed opacity-60" : ""} ${className}`}>
      {control}
      <span className="min-w-0">
        {label && <span className="block text-xs font-medium text-[var(--ink)]">{label}</span>}
        {description && (
          <span className="mt-0.5 block text-[11px] leading-relaxed text-[var(--ink-2)]">{description}</span>
        )}
      </span>
    </label>
  );
};

export default ToggleSwitch;
