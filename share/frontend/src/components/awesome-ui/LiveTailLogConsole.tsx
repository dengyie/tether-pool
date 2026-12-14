// Source: awesome-ui v3.19.0 llms.txt #215
import React from "react";
import { UiIcon } from "./UiIcon";

export interface TailLogLine {
  ts?: string;
  level: "info" | "warn" | "error" | "success";
  message: string;
  source?: string;
}

export interface LiveTailLogConsoleProps {
  lines: TailLogLine[];
  sources?: string[];
  liveTail?: boolean;
  searchPlaceholder?: string;
  timezone?: string;
  maxLines?: number;
  onSearch?: (query: string) => void;
  onLiveTailChange?: (enabled: boolean) => void;
}

const LEVEL_DOT: Record<string, string> = {
  info: "bg-[var(--accent)]",
  warn: "bg-[var(--warn)]",
  error: "bg-[var(--bad)]",
  success: "bg-[var(--ok)]",
};

export default function LiveTailLogConsole({
  lines,
  sources = [],
  liveTail = true,
  searchPlaceholder = "过滤脱敏日志…",
  timezone = "UTC",
  maxLines = 200,
  onSearch,
  onLiveTailChange,
}: LiveTailLogConsoleProps) {
  const [query, setQuery] = React.useState("");
  const [follow, setFollow] = React.useState(liveTail);

  React.useEffect(() => {
    setFollow(liveTail);
  }, [liveTail]);

  const filtered = React.useMemo(() => {
    const base = query
      ? lines.filter(
          (line) =>
            line.message.toLowerCase().includes(query.toLowerCase()) ||
            (line.source || "").toLowerCase().includes(query.toLowerCase())
        )
      : lines;
    return maxLines > 0 ? base.slice(-maxLines) : base;
  }, [lines, query, maxLines]);

  return (
    <div
      data-live-tail-console
      className="w-full overflow-hidden rounded-2xl border border-[var(--line)] bg-neutral-950 shadow-[var(--shadow)]"
    >
      <div className="flex flex-wrap items-center gap-2 border-b border-neutral-800 px-3 py-2">
        {sources.length ? (
          <select
            data-tail-source
            aria-label="日志来源"
            className="rounded-lg border border-neutral-700 bg-neutral-900 px-2 py-1 text-xs text-neutral-200 focus-visible:outline-none"
            onChange={(event) => setQuery(event.target.value === "all" ? "" : event.target.value)}
          >
            <option value="all">全部来源</option>
            {sources.map((source) => (
              <option key={source} value={source}>
                {source}
              </option>
            ))}
          </select>
        ) : null}
        <div className="relative min-w-[160px] flex-1">
          <UiIcon
            name="search"
            size={13}
            className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-neutral-500"
          />
          <input
            type="text"
            value={query}
            placeholder={searchPlaceholder}
            data-tail-search
            onChange={(event) => {
              setQuery(event.target.value);
              onSearch?.(event.target.value);
            }}
            className="w-full rounded-lg border border-neutral-700 bg-neutral-900 py-1 pl-8 pr-2 text-xs text-neutral-200 placeholder:text-neutral-500 focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-neutral-500"
          />
        </div>
        <button
          type="button"
          data-tail-follow
          onClick={() => {
            const next = !follow;
            setFollow(next);
            onLiveTailChange?.(next);
          }}
          className={`inline-flex shrink-0 items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-neutral-500 ${
            follow
              ? "border border-emerald-500/40 bg-emerald-500/15 text-emerald-400"
              : "border border-neutral-700 bg-neutral-900 text-neutral-300"
          }`}
        >
          <UiIcon name="zap" size={12} />
          实时跟踪
        </button>
        {timezone ? (
          <span className="font-mono-code shrink-0 rounded-md border border-neutral-700 px-1.5 py-0.5 text-[10px] text-neutral-400">
            {timezone}
          </span>
        ) : null}
      </div>
      <div
        data-tail-lines
        className="font-mono-code max-h-72 overflow-y-auto px-3 py-2.5 text-xs leading-5 text-neutral-300"
      >
        {filtered.length === 0 ? (
          <p className="py-5 text-center text-neutral-500">暂无匹配日志记录</p>
        ) : (
          filtered.map((line, index) => (
            <div key={index} data-tail-line className="flex items-start gap-2 whitespace-pre-wrap break-all">
              {line.ts ? <span className="shrink-0 text-neutral-500">{line.ts}</span> : null}
              <span className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${LEVEL_DOT[line.level] || LEVEL_DOT.info}`} />
              <span className="min-w-0 flex-1 text-neutral-300">{line.message}</span>
              {line.source ? (
                <span className="shrink-0 rounded bg-neutral-800 px-1.5 text-[10px] text-neutral-400">
                  {line.source}
                </span>
              ) : null}
            </div>
          ))
        )}
      </div>
    </div>
  );
}
