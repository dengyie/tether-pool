// Source: awesome-ui v3.19.0 llms.txt #229
/**
 * NoResultsState - Search no-results empty state: illustration slot, the
 * original query in quotes, suggestion chips that re-run the search and a
 * clear-filters ghost action (search zero-results pattern).
 */
import React from "react";
import { UiIcon } from "./UiIcon";

export interface NoResultsStateProps {
  query?: string;
  suggestions?: string[];
  clearLabel?: string;
  didYouMeanLabel?: string;
  children?: React.ReactNode;
  className?: string;
  onSuggestion?: (suggestion: string) => void;
  onClearFilters?: () => void;
}

export const NoResultsState: React.FC<NoResultsStateProps> = ({
  query = "",
  suggestions = [],
  clearLabel = "清除全部筛选",
  didYouMeanLabel = "猜你想搜",
  children,
  className = "",
  onSuggestion,
  onClearFilters,
}) => {
  const list = Array.isArray(suggestions) ? suggestions : [];

  return (
    <div data-noresults-state className={`flex w-full flex-col items-center justify-center gap-4 rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass px-6 py-14 text-center shadow-[var(--shadow)] ${className}`}>
      {children || (
        <div data-noresults-illustration aria-hidden="true" className="flex h-14 w-14 items-center justify-center rounded-2xl bg-[var(--surface-2)] text-[var(--ink-3)]">
          <UiIcon name="search" size={24} />
        </div>
      )}
      <div className="space-y-1.5">
        <p data-noresults-title className="text-base font-semibold text-[var(--ink)]">
          未找到匹配结果 {query ? <span data-noresults-query className="font-mono-code text-[var(--accent-ink)]">“{query}”</span> : null}
        </p>
        <p data-noresults-description className="mx-auto max-w-md text-xs leading-relaxed text-[var(--ink-2)]">请尝试更换关键词或清除筛选条件以扩大搜索范围。</p>
      </div>
      {list.length ? (
        <div data-noresults-suggestions className="flex flex-wrap items-center justify-center gap-2">
          <span className="text-xs text-[var(--ink-3)]">{didYouMeanLabel}</span>
          {list.map((s) => (
            <button
              key={s}
              type="button"
              data-noresults-suggestion={s}
              onClick={() => onSuggestion?.(s)}
              className="rounded-full border border-[var(--line-2)] bg-[var(--paper)] px-3 py-1 text-xs font-medium text-[var(--ink-2)] transition-colors hover:border-[var(--accent)] hover:text-[var(--accent-ink)]"
            >
              {s}
            </button>
          ))}
        </div>
      ) : null}
      <button type="button" data-noresults-clear onClick={() => onClearFilters?.()} className="rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-4 py-2 text-xs font-semibold text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)]">{clearLabel}</button>
    </div>
  );
};

export default NoResultsState;
