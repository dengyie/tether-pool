// Source: awesome-ui v3.19.0 llms.txt #237
import React from "react";
import { UiIcon, isUiIconName, type UiIconName } from "./UiIcon";

export interface McpClientTab {
  id: string;
  label: string;
  /** Icon name or short mark shown in the tab */
  mark?: UiIconName | string;
  /** Connection steps shown for this client */
  steps: string[];
  /** Optional config snippet rendered in a code block */
  snippet?: string;
}

export interface McpConnectPanelProps {
  title?: string;
  description?: string;
  clients: McpClientTab[];
  /** Called when the user copies the config snippet */
  onCopy?: (client: McpClientTab) => void;
  className?: string;
}

/**
 * McpConnectPanel - 客户端连接与配置指南面板：支持客户端标签切换、编号步骤与可复制配置片段。
 */
export default function McpConnectPanel({
  title = "快速接入指南",
  description = "选择对应的客户端类型，按步骤完成配置导入。",
  clients,
  onCopy,
  className = "",
}: McpConnectPanelProps) {
  const [active, setActive] = React.useState(clients[0]?.id ?? "");
  const [copied, setCopied] = React.useState(false);
  const client = clients.find((c) => c.id === active) ?? clients[0];

  React.useEffect(() => {
    if (clients.length > 0 && !clients.some((c) => c.id === active)) {
      setActive(clients[0].id);
    }
  }, [clients, active]);

  React.useEffect(() => {
    if (!copied) return;
    const t = setTimeout(() => setCopied(false), 1600);
    return () => clearTimeout(t);
  }, [copied]);

  if (!client) return null;

  return (
    <div
      data-mcp-panel
      className={`rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass-card p-5 shadow-[var(--shadow)] ${className}`}
    >
      <p data-mcp-title className="text-sm font-semibold text-[var(--ink)]">
        {title}
      </p>
      <p data-mcp-description className="mt-1 text-xs leading-relaxed text-[var(--ink-2)]">
        {description}
      </p>

      <div data-mcp-tabs className="mt-4 flex flex-wrap gap-1 border-b border-[var(--line)]">
        {clients.map((c) => (
          <button
            key={c.id}
            type="button"
            data-mcp-tab={c.id}
            aria-selected={c.id === client.id}
            onClick={() => {
              setActive(c.id);
              setCopied(false);
            }}
            className={`-mb-px flex items-center gap-1.5 border-b-2 px-3 py-2 text-xs font-semibold transition-colors ${
              c.id === client.id
                ? "border-[var(--accent)] text-[var(--accent-ink)]"
                : "border-transparent text-[var(--ink-2)] hover:text-[var(--ink)]"
            }`}
          >
            {c.mark &&
              (isUiIconName(c.mark) ? (
                <UiIcon name={c.mark} size={13} />
              ) : (
                <span aria-hidden="true">{c.mark}</span>
              ))}
            {c.label}
          </button>
        ))}
      </div>

      <ol data-mcp-steps className="mt-4 space-y-2.5">
        {client.steps.map((step, i) => (
          <li key={i} data-mcp-step className="flex items-start gap-2.5 text-xs leading-relaxed text-[var(--ink-2)]">
            <span className="font-mono-code tabular mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-[var(--accent-wash)] text-[10px] font-bold text-[var(--accent-ink)]">
              {i + 1}
            </span>
            <span className="min-w-0 text-[var(--ink)]">{step}</span>
          </li>
        ))}
      </ol>

      {client.snippet && (
        <div data-mcp-snippet className="mt-4">
          <div className="relative overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--sunken)]">
            <pre className="font-mono-code overflow-x-auto p-3.5 pr-16 text-[11px] leading-relaxed text-[var(--ink)]">
              <code>{client.snippet}</code>
            </pre>
            <button
              type="button"
              data-mcp-copy
              onClick={() => {
                setCopied(true);
                onCopy?.(client);
              }}
              className="absolute right-2.5 top-2.5 inline-flex items-center gap-1 rounded-lg border border-[var(--line-2)] bg-[var(--surface)] px-2.5 py-1 text-[10px] font-semibold text-[var(--ink)] transition-colors hover:border-[var(--accent)] hover:text-[var(--accent-ink)]"
            >
              <UiIcon name={copied ? "check" : "copy"} size={11} />
              <span>{copied ? "已复制" : "复制"}</span>
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
