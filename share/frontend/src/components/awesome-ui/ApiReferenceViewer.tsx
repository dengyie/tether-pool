// Source: awesome-ui v3.19.0 llms.txt #196
/**
 * ApiReferenceViewer - 接口参考面板：请求方法徽标、端点地址、参数说明、折叠响应示例与右侧调用示例面板。
 */
import React from "react";
import { UiIcon } from "./UiIcon";

export interface ApiParam {
  name: string;
  type: string;
  meta?: string;
  required?: boolean;
  description: string;
}

export interface ApiResponse {
  status: string;
  tone?: "success" | "error" | "info" | "warning";
  label: string;
  schema: string;
  body: string;
}

export interface ApiLanguage {
  id: string;
  label: string;
  sample: string;
}

export interface ApiReferenceViewerProps {
  title?: string;
  method?: string;
  endpoint?: string;
  paramsTitle?: string;
  params?: ApiParam[];
  responsesTitle?: string;
  responses?: ApiResponse[];
  languages?: ApiLanguage[];
  activeLanguageId?: string;
  responseTitle?: string;
  className?: string;
  onParamClick?: (param: ApiParam) => void;
  onLanguageChange?: (language: ApiLanguage) => void;
}

const METHOD_STYLES: Record<string, string> = {
  GET: "bg-[var(--ok-wash)] text-[var(--ok)]",
  POST: "bg-[var(--accent-wash)] text-[var(--accent-ink)]",
  PUT: "bg-[var(--warn-wash)] text-[var(--warn)]",
  PATCH: "bg-[var(--accent-wash)] text-[var(--accent-ink)]",
  DELETE: "bg-[var(--bad-wash)] text-[var(--bad)]",
};

const TONE_STYLES: Record<string, string> = {
  success: "bg-[var(--ok-wash)] text-[var(--ok)]",
  error: "bg-[var(--bad-wash)] text-[var(--bad)]",
  info: "bg-[var(--accent-wash)] text-[var(--accent-ink)]",
  warning: "bg-[var(--warn-wash)] text-[var(--warn)]",
};

export default function ApiReferenceViewer({
  title = "接口参考",
  method = "GET",
  endpoint = "/sub",
  paramsTitle = "请求参数",
  params = [],
  responsesTitle = "响应示例",
  responses = [],
  languages = [],
  activeLanguageId,
  responseTitle = "响应结果",
  className = "",
  onParamClick,
  onLanguageChange,
}: ApiReferenceViewerProps) {
  const [openStatuses, setOpenStatuses] = React.useState<string[]>(
    responses[0]?.status ? [responses[0].status] : []
  );
  const [selectedStatus, setSelectedStatus] = React.useState<string>(
    responses[0]?.status ?? ""
  );
  const [activeLang, setActiveLang] = React.useState(activeLanguageId || languages[0]?.id || "");
  const [copiedKey, setCopiedKey] = React.useState<"sample" | "response" | null>(null);

  React.useEffect(() => {
    if (activeLanguageId && languages.some((l) => l.id === activeLanguageId)) {
      setActiveLang(activeLanguageId);
    } else if (languages.length > 0 && !languages.some((l) => l.id === activeLang)) {
      setActiveLang(languages[0].id);
    }
  }, [activeLanguageId, languages, activeLang]);

  React.useEffect(() => {
    if (responses.length > 0 && !responses.some((r) => r.status === selectedStatus)) {
      setSelectedStatus(responses[0].status);
      setOpenStatuses([responses[0].status]);
    }
  }, [responses, selectedStatus]);

  const copyContent = async (key: "sample" | "response", text: string) => {
    if (!text) return;
    try {
      await navigator.clipboard?.writeText(text);
      setCopiedKey(key);
      window.setTimeout(() => setCopiedKey((prev) => (prev === key ? null : prev)), 1500);
    } catch {
      setCopiedKey(null);
    }
  };

  const toggle = (status: string) => {
    setSelectedStatus(status);
    setOpenStatuses((prev) =>
      prev.includes(status) ? prev.filter((s) => s !== status) : [...prev, status]
    );
  };

  const lang = languages.find((l) => l.id === activeLang) ?? languages[0];
  const activeResponse =
    responses.find((r) => r.status === selectedStatus) ??
    responses.find((r) => openStatuses.includes(r.status)) ??
    responses[0];
  const methodCls = METHOD_STYLES[method.toUpperCase()] ?? METHOD_STYLES.GET;
  const endpointPath = React.useMemo(() => {
    try {
      const parsed = new URL(endpoint, "http://localhost");
      const search = parsed.search ? decodeURIComponent(parsed.search) : "";
      const pathname = parsed.pathname ? decodeURIComponent(parsed.pathname) : endpoint;
      return `${pathname}${search}` || endpoint;
    } catch {
      return endpoint;
    }
  }, [endpoint]);
  const activeToneCls = TONE_STYLES[activeResponse?.tone || "success"] ?? TONE_STYLES.success;

  return (
    <div data-api-viewer className={`grid w-full gap-4 lg:grid-cols-2 ${className}`}>
      {/* left: definition */}
      <div
        data-api-definition
        className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-5 shadow-[var(--shadow)] sm:p-6"
      >
        <h2 data-api-title className="text-base font-bold text-[var(--ink)] sm:text-lg">
          {title}
        </h2>
        <div className="mt-3 flex items-center gap-2.5">
          <span
            data-api-method
            className={`font-mono-code rounded-md px-2 py-1 text-xs font-bold ${methodCls}`}
          >
            {method.toUpperCase()}
          </span>
          <code data-api-endpoint className="font-mono-code truncate text-xs text-[var(--ink)] sm:text-sm">
            {endpoint}
          </code>
        </div>

        {params.length > 0 && (
          <>
            <p
              data-api-params-title
              className="mt-6 border-b border-[var(--line)] pb-2 text-xs font-semibold uppercase tracking-wider text-[var(--ink-3)]"
            >
              {paramsTitle}
            </p>
            <div data-api-params className="mt-4 space-y-4">
              {params.map((param) => (
                <button
                  key={param.name}
                  data-api-param={param.name}
                  type="button"
                  onClick={() => onParamClick?.(param)}
                  className="block w-full rounded-xl p-2 -mx-2 text-left transition-colors hover:bg-[var(--surface-2)]/55"
                >
                  <p className="font-mono-code text-xs text-[var(--ink)] sm:text-sm">
                    <span className="font-semibold">{param.name}</span>{" "}
                    <span className="text-[var(--ink-2)]">
                      {param.type}
                      {param.meta ? ` · ${param.meta}` : ""}
                    </span>{" "}
                    {param.required ? (
                      <span className="ml-1 rounded bg-[var(--bad-wash)] px-1.5 py-0.5 font-sans text-[10px] font-semibold text-[var(--bad)]">
                        必填
                      </span>
                    ) : (
                      <span className="ml-1 rounded bg-[var(--surface-2)] px-1.5 py-0.5 font-sans text-[10px] font-medium text-[var(--ink-3)]">
                        可选
                      </span>
                    )}
                  </p>
                  <p className="mt-1 text-xs leading-relaxed text-[var(--ink-2)]">
                    {param.description}
                  </p>
                </button>
              ))}
            </div>
          </>
        )}

        {responses.length > 0 && (
          <>
            <p
              data-api-responses-title
              className="mt-6 border-b border-[var(--line)] pb-2 text-xs font-semibold uppercase tracking-wider text-[var(--ink-3)]"
            >
              {responsesTitle}
            </p>
            <div data-api-responses className="mt-4 space-y-2">
              {responses.map((response) => {
                const open = openStatuses.includes(response.status);
                const toneCls = TONE_STYLES[response.tone ?? "success"] ?? TONE_STYLES.success;
                return (
                  <div
                    key={response.status}
                    data-api-response={response.status}
                    className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/50"
                  >
                    <button
                      data-api-response-toggle
                      type="button"
                      aria-expanded={open}
                      onClick={() => toggle(response.status)}
                      className="flex w-full items-center gap-2.5 px-3.5 py-2.5 text-left"
                    >
                      <UiIcon
                        name={open ? "chevron-down" : "chevron-right"}
                        size={13}
                        className="shrink-0 text-[var(--ink-3)]"
                      />
                      <span className={`font-mono-code rounded px-2 py-0.5 text-xs font-bold ${toneCls}`}>
                        {response.status}
                      </span>
                      <span className="text-xs font-medium text-[var(--ink)]">{response.label}</span>
                    </button>
                    {open && (
                      <div
                        data-api-response-schema
                        className="border-t border-[var(--line)] px-3.5 py-2"
                      >
                        <code className="font-mono-code text-[11px] text-[var(--ink-2)]">
                          {response.schema}
                        </code>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </>
        )}
      </div>

      {/* right: code panel */}
      <div
        data-api-code-panel
        className="flex flex-col overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass shadow-[var(--shadow)]"
      >
        <div className="flex items-center justify-between border-b border-[var(--line)] bg-[var(--surface-2)]/50 px-4 py-2.5">
          <div className="flex min-w-0 items-center gap-2">
            <span className={`font-mono-code rounded px-2 py-0.5 text-xs font-bold ${methodCls}`}>
              {method.toUpperCase()}
            </span>
            <code data-api-code-path className="font-mono-code truncate text-xs text-[var(--ink)]">
              {endpointPath}
            </code>
          </div>
          {languages.length > 0 && (
            <select
              data-api-language-select
              value={activeLang}
              onChange={(e) => {
                setActiveLang(e.target.value);
                const next = languages.find((l) => l.id === e.target.value);
                if (next) onLanguageChange?.(next);
              }}
              className="rounded-lg border border-[var(--line-2)] bg-[var(--surface)] px-2.5 py-1 text-xs text-[var(--ink)] outline-none"
            >
              {languages.map((l) => (
                <option key={l.id} value={l.id}>
                  {l.label}
                </option>
              ))}
            </select>
          )}
        </div>
        {lang?.sample && (
          <div className="relative border-b border-[var(--line)] bg-[var(--sunken)]">
            <pre
              data-api-sample
              className="font-mono-code overflow-x-auto px-4 py-3 pr-16 text-xs leading-relaxed text-[var(--ink)]"
            >
              {lang.sample}
            </pre>
            <button
              type="button"
              onClick={() => void copyContent("sample", lang.sample)}
              aria-label="复制调用示例"
              className="absolute right-2.5 top-2 inline-flex items-center gap-1 rounded-lg border border-[var(--line)] bg-[var(--surface)] px-2 py-1 text-[10px] font-medium text-[var(--ink-2)] transition-colors hover:text-[var(--ink)]"
            >
              <UiIcon name={copiedKey === "sample" ? "check" : "copy"} size={11} className={copiedKey === "sample" ? "text-[var(--ok)]" : ""} />
              <span>{copiedKey === "sample" ? "已复制" : "复制"}</span>
            </button>
          </div>
        )}
        {activeResponse && (
          <>
            <div className="flex items-center justify-between gap-2.5 border-b border-[var(--line)] px-4 py-2.5">
              <div className="flex items-center gap-2.5">
                <span className={`font-mono-code rounded px-2 py-0.5 text-xs font-bold ${activeToneCls}`}>
                  {activeResponse.status}
                </span>
                <span className="text-xs font-medium text-[var(--ink-2)]">
                  {activeResponse.label || responseTitle}
                </span>
              </div>
              {activeResponse.body ? (
                <button
                  type="button"
                  onClick={() => void copyContent("response", activeResponse.body)}
                  aria-label="复制响应示例"
                  className="inline-flex items-center gap-1 rounded-lg border border-[var(--line)] bg-[var(--paper)] px-2 py-1 text-[10px] font-medium text-[var(--ink-2)] transition-colors hover:text-[var(--ink)]"
                >
                  <UiIcon name={copiedKey === "response" ? "check" : "copy"} size={11} className={copiedKey === "response" ? "text-[var(--ok)]" : ""} />
                  <span>{copiedKey === "response" ? "已复制" : "复制"}</span>
                </button>
              ) : null}
            </div>
            <pre
              data-api-json
              className="font-mono-code flex-1 overflow-auto bg-[var(--surface)] px-4 py-3 text-xs leading-relaxed text-[var(--ink)]"
            >
              {activeResponse.body}
            </pre>
          </>
        )}
      </div>
    </div>
  );
}

export { ApiReferenceViewer };
