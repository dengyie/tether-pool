// Source: awesome-ui v3.19.0 llms.txt #17
import React, { useState } from "react";
import { UiIcon } from "./UiIcon";

export interface CodeBlockProps {
  code: string;
  language?: string;
  filename?: string;
  showLineNumbers?: boolean;
  showCopy?: boolean;
  maxHeight?: string;
  className?: string;
}

export const CodeBlock: React.FC<CodeBlockProps> = ({
  code,
  language = "",
  filename,
  showLineNumbers = false,
  showCopy = true,
  maxHeight,
  className = "",
}) => {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  const lines = String(code ?? "").replace(/\n$/, "").split("\n");

  return (
    <div
      className={`font-mono-code group relative overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--sunken)] mc-glass text-sm ${className}`}
    >
      {/* Header */}
      {(language || filename || showCopy) && (
        <div className="flex items-center justify-between border-b border-[var(--line)] bg-[var(--surface-2)]/70 px-3.5 py-2">
          <div className="flex min-w-0 items-center gap-2 text-xs text-[var(--ink-2)]">
            <UiIcon name="terminal" size={13} className="shrink-0 text-[var(--ink-3)]" />
            {filename && (
              <span className="truncate font-medium text-[var(--ink)]">
                {filename}
              </span>
            )}
            {language && (
              <span className="shrink-0 rounded bg-[var(--surface)] px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-[var(--ink-2)]">
                {language}
              </span>
            )}
          </div>
          {showCopy && (
            <button
              type="button"
              onClick={handleCopy}
              className="flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-xs text-[var(--ink-2)] transition-colors hover:bg-[var(--surface)] hover:text-[var(--ink)]"
              aria-label="复制代码"
            >
              <UiIcon name={copied ? "check" : "copy"} size={13} className={copied ? "text-[var(--ok)]" : ""} />
              <span className="hidden sm:inline">{copied ? "已复制" : "复制"}</span>
            </button>
          )}
        </div>
      )}

      {/* Body */}
      <div
        className="overflow-auto p-3.5 text-[13px] leading-relaxed text-[var(--ink)]"
        style={maxHeight ? { maxHeight } : undefined}
      >
        <pre className="whitespace-pre">
          {showLineNumbers ? (
            <code>
              {lines.map((line, idx) => (
                <div key={idx} className="flex">
                  <span className="w-8 shrink-0 select-none pr-3 text-right text-[var(--ink-3)]">
                    {idx + 1}
                  </span>
                  <span className="flex-1">{line || " "}</span>
                </div>
              ))}
            </code>
          ) : (
            <code>{code}</code>
          )}
        </pre>
      </div>
    </div>
  );
};
export default CodeBlock;
