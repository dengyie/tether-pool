// Source: awesome-ui v3.19.0 llms.txt #83
import React from "react";
import { UiIcon } from "./UiIcon";

export interface FormFieldOption {
  label: string;
  value: string;
}

export interface FormFieldProps {
  label: string;
  htmlFor?: string;
  required?: boolean;
  optional?: boolean;
  hint?: string;
  error?: string;
  counter?: { value: number; max: number };
  helperFooter?: string;
  children?: React.ReactNode;
  className?: string;
}

export const FormField: React.FC<FormFieldProps> = ({
  label,
  htmlFor,
  required = false,
  optional = false,
  hint,
  error,
  counter,
  helperFooter,
  children,
  className = "",
}) => (
  <div
    data-form-field
    className={`flex flex-col gap-1.5 ${className}`}
    aria-invalid={error ? "true" : undefined}
  >
    <label
      htmlFor={htmlFor}
      className="flex items-center gap-1.5 text-xs font-semibold text-[var(--ink)]"
    >
      {required ? (
        <span aria-hidden="true" className="text-[var(--bad)]">*</span>
      ) : null}
      {label}
      {optional ? (
        <span className="text-[11px] font-normal text-[var(--ink-3)]">(可选)</span>
      ) : null}
    </label>
    {children}
    {error ? (
      <p className="flex items-center gap-1 text-xs font-medium text-[var(--bad)]">
        <UiIcon name="alert-triangle" size={12} />
        {error}
      </p>
    ) : hint ? (
      <p className="text-[11px] text-[var(--ink-3)]">{hint}</p>
    ) : null}
    {counter ? (
      <p className="tabular self-end text-[11px] text-[var(--ink-3)]">
        {counter.value}/{counter.max}
      </p>
    ) : null}
    {helperFooter ? (
      <p className="text-[11px] text-[var(--ink-3)]">{helperFooter}</p>
    ) : null}
  </div>
);

export default FormField;
