// Source: awesome-ui v3.19.0 llms.txt #188
/**
 * EventTagGrid - 分组键值标签网格：用于展示路由、元数据、技术参数或事件详情标签。
 */
import React from "react";

export interface EventTag {
  key: string;
  value: string;
  link?: boolean;
}

export interface EventTagGroup {
  id: string;
  title: string;
  tags: EventTag[];
}

export interface EventTagGridProps {
  title?: string;
  scopes?: string[];
  activeScope?: string;
  groups?: EventTagGroup[];
  emptyText?: string;
  className?: string;
  onTagClick?: (tag: EventTag, group: EventTagGroup) => void;
  onScopeChange?: (scope: string) => void;
}

export default function EventTagGrid({
  title = "标签属性",
  scopes = [],
  activeScope,
  groups = [],
  emptyText = "暂无标签数据",
  className = "",
  onTagClick,
  onScopeChange,
}: EventTagGridProps) {
  return (
    <div
      data-tag-grid
      className={`w-full overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] shadow-[var(--shadow)] ${className}`}
    >
      <div
        data-tag-grid-header
        className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] px-4 py-3"
      >
        <p data-tag-grid-title className="text-sm font-semibold text-[var(--ink)]">
          {title}
        </p>
        {scopes.length > 0 && (
          <div
            data-tag-grid-scopes
            className="inline-flex items-center gap-0.5 rounded-lg border border-[var(--line)] bg-[var(--surface-2)] p-0.5"
          >
            {scopes.map((scope) => {
              const active = scope === (activeScope ?? scopes[0]);
              return (
                <button
                  key={scope}
                  type="button"
                  data-tag-scope={scope}
                  aria-pressed={active}
                  onClick={() => {
                    onScopeChange?.(scope);
                    onTagClick?.(
                      { key: scope, value: scope },
                      { id: "scope", title: scope, tags: [] }
                    );
                  }}
                  className={`rounded-md px-2.5 py-0.5 text-[11px] font-medium transition-colors ${
                    active
                      ? "bg-[var(--surface)] text-[var(--ink)] shadow-xs font-semibold"
                      : "text-[var(--ink-2)] hover:text-[var(--ink)]"
                  }`}
                >
                  {scope}
                </button>
              );
            })}
          </div>
        )}
      </div>

      <div
        data-tag-grid-body
        className="grid grid-cols-1 gap-x-8 gap-y-5 px-4 py-4 md:grid-cols-2"
      >
        {groups.length === 0 ? (
          <p className="col-span-full py-4 text-center text-xs text-[var(--ink-3)]">{emptyText}</p>
        ) : (
          groups.map((group) => (
            <div key={group.id} data-tag-group={group.id} className="space-y-2">
              {group.title ? (
                <h4
                  data-tag-group-title={group.id}
                  className="border-b border-[var(--line)] pb-1 text-[11px] font-semibold uppercase tracking-wider text-[var(--ink-3)]"
                >
                  {group.title}
                </h4>
              ) : null}
              <dl className="flex flex-col gap-2">
                {group.tags.map((tag) => (
                  <div
                    key={tag.key}
                    data-tag-row
                    className="grid grid-cols-[minmax(6rem,8.5rem)_1fr] items-baseline gap-2 text-xs"
                  >
                    <dt
                      data-tag-key
                      className="font-mono-code truncate text-[11px] text-[var(--ink-3)]"
                      title={tag.key}
                    >
                      {tag.key}
                    </dt>
                    <dd className="min-w-0">
                      <button
                        type="button"
                        data-tag-value={tag.value}
                        onClick={() => onTagClick?.(tag, group)}
                        className={`block max-w-full truncate rounded-md px-1.5 py-0.5 text-left transition-colors ${
                          tag.link
                            ? "bg-[var(--accent-wash)]/70 font-medium text-[var(--accent-ink)] hover:bg-[var(--accent-wash)]"
                            : "text-[var(--ink)] hover:bg-[var(--surface-2)]"
                        }`}
                        title={tag.value}
                      >
                        {tag.value}
                      </button>
                    </dd>
                  </div>
                ))}
              </dl>
            </div>
          ))
        )}
      </div>
    </div>
  );
}

export { EventTagGrid };
