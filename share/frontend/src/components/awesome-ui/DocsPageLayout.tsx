// Source: awesome-ui v3.19.0 llms.txt #203
/**
 * DocsPageLayout - 文档阅读壳层：支持可选左侧目录、中心正文区（复制本页、提示框、卡片网格、代码块）与右侧悬浮本页目录。
 */
import React from "react";
import { UiIcon, isUiIconName, type UiIconName } from "./UiIcon";

export interface DocsNavItem {
  id: string;
  label: string;
  icon?: UiIconName | string;
  badge?: string;
}

export interface DocsNavGroup {
  label: string;
  items: DocsNavItem[];
}

export interface DocsCard {
  title: string;
  description: string;
  icon?: UiIconName | string;
  href?: string;
}

export interface DocsCodeExample {
  filename: string;
  language: string;
  code: string;
}

export type DocsBlock =
  | { type: "paragraph"; text: string }
  | { type: "callout"; tone?: "info" | "success" | "warning"; title?: string; text: string }
  | { type: "heading"; text: string; anchor: string }
  | { type: "cards"; cards: DocsCard[] }
  | { type: "code"; example: DocsCodeExample };

export interface DocsTocItem {
  id: string;
  label: string;
}

export interface DocsPageLayoutProps {
  topLinks?: DocsNavItem[];
  navGroups?: DocsNavGroup[];
  hideLeftNav?: boolean;
  title?: string;
  copyLabel?: string;
  blocks?: DocsBlock[];
  toc?: DocsTocItem[];
  activeTocId?: string;
  children?: React.ReactNode;
  className?: string;
  onNavClick?: (item: DocsNavItem) => void;
  onTocClick?: (item: DocsTocItem) => void;
  onCopyPage?: () => void;
}

export default function DocsPageLayout({
  topLinks = [],
  navGroups = [],
  hideLeftNav = false,
  title = "接入文档",
  copyLabel = "复制本页",
  blocks = [],
  toc = [],
  activeTocId = "",
  children,
  className = "",
  onNavClick,
  onTocClick,
  onCopyPage,
}: DocsPageLayoutProps) {
  const [activeId, setActiveId] = React.useState(activeTocId || toc[0]?.id || "");
  const [copied, setCopied] = React.useState(false);

  React.useEffect(() => {
    if (activeTocId) setActiveId(activeTocId);
  }, [activeTocId]);

  const calloutStyles: Record<string, string> = {
    info: "border-[var(--accent)]/25 bg-[var(--accent-wash)] text-[var(--ink)]",
    success: "border-[var(--ok)]/25 bg-[var(--ok-wash)] text-[var(--ink)]",
    warning: "border-[var(--warn)]/30 bg-[var(--warn-wash)] text-[var(--ink)]",
  };
  const calloutIconName: Record<string, UiIconName> = {
    info: "info",
    success: "check-circle",
    warning: "alert-triangle",
  };
  const calloutIconColor: Record<string, string> = {
    info: "text-[var(--accent)]",
    success: "text-[var(--ok)]",
    warning: "text-[var(--warn)]",
  };

  const renderBlock = (block: DocsBlock, index: number) => {
    if (block.type === "paragraph") {
      return (
        <p key={index} className="text-sm leading-7 text-[var(--ink-2)]">
          {block.text}
        </p>
      );
    }
    if (block.type === "callout") {
      const tone = block.tone ?? "info";
      return (
        <div
          key={index}
          data-docspage-callout
          className={`rounded-2xl border mc-glass p-4 ${calloutStyles[tone] ?? calloutStyles.info}`}
        >
          {block.title && (
            <p className="flex items-center gap-2 text-sm font-semibold text-[var(--ink)]">
              <UiIcon
                name={calloutIconName[tone] ?? "info"}
                size={15}
                className={calloutIconColor[tone] ?? "text-[var(--accent)]"}
              />
              <span>{block.title}</span>
            </p>
          )}
          <p className={`${block.title ? "mt-1.5" : ""} text-sm leading-relaxed text-[var(--ink-2)]`}>
            {block.text}
          </p>
        </div>
      );
    }
    if (block.type === "heading") {
      return (
        <h2
          key={index}
          id={block.anchor}
          data-docspage-heading={block.anchor}
          className="font-serif-display scroll-mt-20 pt-2 text-xl font-semibold text-[var(--ink)]"
        >
          {block.text}
        </h2>
      );
    }
    if (block.type === "cards") {
      return (
        <div key={index} data-docspage-cards className="grid gap-3.5 sm:grid-cols-2">
          {block.cards.map((card) => (
            <a
              key={card.title}
              data-docspage-card={card.title}
              href={card.href ?? "#"}
              className="rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass p-4 shadow-xs transition-all hover:border-[var(--accent)]/60 hover:bg-[var(--surface-2)]/40 hover:no-underline"
            >
              <p className="flex items-center gap-2 text-sm font-semibold text-[var(--ink)]">
                {card.icon &&
                  (isUiIconName(card.icon) ? (
                    <UiIcon name={card.icon} size={15} className="text-[var(--accent)]" />
                  ) : (
                    <span aria-hidden="true">{card.icon}</span>
                  ))}
                {card.title}
              </p>
              <p className="mt-1.5 text-xs leading-relaxed text-[var(--ink-2)]">{card.description}</p>
            </a>
          ))}
        </div>
      );
    }
    return (
      <div
        key={index}
        data-docspage-code
        className="overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--sunken)] mc-glass"
      >
        <div className="flex items-center justify-between border-b border-[var(--line)] bg-[var(--surface-2)]/60 px-4 py-2">
          <span className="text-xs font-medium text-[var(--ink-2)]">{block.example.filename}</span>
          <span className="font-mono-code text-[10px] uppercase tracking-wide text-[var(--ink-3)]">
            {block.example.language}
          </span>
        </div>
        <pre className="font-mono-code overflow-x-auto px-4 py-3 text-xs leading-relaxed text-[var(--ink)]">
          <code>{block.example.code}</code>
        </pre>
      </div>
    );
  };

  const gridCols = hideLeftNav
    ? "lg:grid-cols-[minmax(0,1fr)_210px]"
    : "lg:grid-cols-[220px_minmax(0,1fr)_200px]";

  return (
    <div data-docspage className={`grid w-full items-start gap-8 ${gridCols} ${className}`}>
      {/* left nav */}
      {!hideLeftNav && (
        <nav data-docspage-nav className="hidden lg:sticky lg:top-8 lg:block lg:self-start">
          {topLinks.length > 0 && (
            <div className="space-y-1">
              {topLinks.map((link) => (
                <button
                  key={link.id}
                  data-docspage-toplink={link.id}
                  type="button"
                  onClick={() => onNavClick?.(link)}
                  className="flex w-full items-center gap-2 rounded-lg px-3 py-1.5 text-left text-sm font-semibold text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)]"
                >
                  {link.icon &&
                    (isUiIconName(link.icon) ? (
                      <UiIcon name={link.icon} size={15} className="text-[var(--accent)]" />
                    ) : (
                      <span aria-hidden="true">{link.icon}</span>
                    ))}
                  {link.label}
                </button>
              ))}
            </div>
          )}
          {navGroups.map((group) => (
            <div key={group.label} data-docspage-group={group.label} className="mt-5">
              <p className="px-3 text-[11px] font-bold uppercase tracking-wider text-[var(--ink-3)]">
                {group.label}
              </p>
              <div className="mt-1.5 space-y-0.5">
                {group.items.map((item) => (
                  <button
                    key={item.id}
                    data-docspage-navitem={item.id}
                    type="button"
                    onClick={() => onNavClick?.(item)}
                    className="flex w-full items-center justify-between gap-2 rounded-lg px-3 py-1.5 text-left text-sm text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)]"
                  >
                    <span className="truncate">{item.label}</span>
                    {item.badge && (
                      <span className="rounded-full bg-[var(--accent-wash)] px-2 py-0.5 text-[10px] font-semibold text-[var(--accent-ink)]">
                        {item.badge}
                      </span>
                    )}
                  </button>
                ))}
              </div>
            </div>
          ))}
        </nav>
      )}

      {/* center article */}
      <article data-docspage-article className="min-w-0">
        <div className="flex flex-wrap items-center justify-between gap-4 border-b border-[var(--line)] pb-4">
          <h1
            data-docspage-title
            className="font-serif-display text-2xl font-semibold tracking-tight text-[var(--ink)] sm:text-3xl"
          >
            {title}
          </h1>
          <button
            data-docspage-copy
            type="button"
            onClick={() => {
              setCopied(true);
              onCopyPage?.();
              window.setTimeout(() => setCopied(false), 1500);
            }}
            className="inline-flex shrink-0 items-center gap-1.5 rounded-xl border border-[var(--line-2)] bg-[var(--surface)] px-3 py-1.5 text-xs font-medium text-[var(--ink)] transition-colors hover:bg-[var(--surface-2)]"
          >
            <UiIcon name={copied ? "check" : "copy"} size={13} className="text-[var(--accent)]" />
            <span>{copied ? "已复制" : copyLabel}</span>
          </button>
        </div>
        <div data-docspage-content className="mt-6 space-y-5">
          {blocks.map(renderBlock)}
        </div>
        {children ? <div className="mt-6">{children}</div> : null}
      </article>

      {/* right toc */}
      {toc.length > 0 && (
        <aside
          data-docspage-toc
          className="hidden lg:sticky lg:top-8 lg:block lg:max-h-[calc(100vh-4rem)] lg:self-start lg:overflow-y-auto"
        >
          <p className="text-[11px] font-semibold uppercase tracking-wider text-[var(--ink-3)]">
            本页目录
          </p>
          <div className="mt-3 space-y-1 border-l border-[var(--line)]">
            {toc.map((item) => {
              const active = item.id === activeId;
              return (
                <button
                  key={item.id}
                  data-docspage-tocitem={item.id}
                  data-docspage-toc-active={active ? "true" : "false"}
                  type="button"
                  onClick={() => {
                    setActiveId(item.id);
                    onTocClick?.(item);
                  }}
                  className={`-ml-px block w-full border-l-2 px-3 py-1.5 text-left text-xs transition-colors ${
                    active
                      ? "border-[var(--accent)] font-semibold text-[var(--ink)]"
                      : "border-transparent text-[var(--ink-2)] hover:text-[var(--ink)]"
                  }`}
                >
                  {item.label}
                </button>
              );
            })}
          </div>
        </aside>
      )}
    </div>
  );
}

export { DocsPageLayout };
