// Source: awesome-ui v3.19.0 llms.txt #72
import React from "react";

export interface ProfileStat {
  label: string;
  value: React.ReactNode;
}

export interface ProfileAction {
  label: string;
  variant?: "primary" | "secondary" | "ghost";
}

export interface ProfileHeaderProps {
  name: string;
  /** Handle shown under the name (without @). */
  handle?: string;
  /** Role or short bio line. */
  headline?: string;
  /** Optional subtitle line. */
  subtitle?: string;
  avatarUrl?: string;
  /** Initials fallback when no avatarUrl is given. */
  initials?: string;
  /** Cover gradient class. */
  coverClass?: string;
  badges?: React.ReactNode;
  stats?: ProfileStat[];
  actions?: React.ReactNode | ProfileAction[];
  /** Status line under the identity. */
  statusText?: string;
  statusTone?: "ok" | "away";
  tabs?: string[];
  activeTab?: string;
  onTabChange?: (tab: string) => void;
  onAction?: (label: string) => void;
  className?: string;
}

const ACTION_VARIANT: Record<string, string> = {
  primary:
    "bg-[var(--accent)] text-[var(--accent-fg)] hover:bg-[var(--accent-hover)] focus-visible:ring-[var(--accent)]",
  secondary:
    "border border-[var(--line-2)] bg-[var(--surface)] text-[var(--ink)] hover:bg-[var(--surface-2)] focus-visible:ring-[var(--accent)]",
  ghost:
    "text-[var(--ink-2)] hover:text-[var(--ink)] hover:bg-[var(--surface-2)] focus-visible:ring-[var(--accent)]",
};

export const ProfileHeader: React.FC<ProfileHeaderProps> = ({
  name,
  handle,
  headline,
  subtitle,
  avatarUrl,
  initials,
  coverClass = "from-orange-600/70 via-amber-500/40 to-transparent",
  badges,
  stats = [],
  actions,
  statusText,
  statusTone = "ok",
  tabs = [],
  activeTab,
  onTabChange,
  onAction,
  className = "",
}) => {
  const initialsFallback = (initials || name || "?")
    .trim()
    .split(/\s+/)
    .map((w) => w[0])
    .slice(0, 2)
    .join("")
    .toUpperCase();

  const subtitleText = subtitle ?? headline;

  return (
    <div
      className={`overflow-hidden rounded-2xl border border-[var(--line)] bg-[var(--surface)] mc-glass-card shadow-[var(--shadow)] ${className}`}
    >
      {/* Subtle 2px top accent stripe */}
      <div aria-hidden="true" className={`h-0.5 w-full bg-gradient-to-r ${coverClass}`} />

      <div className="p-5 sm:p-6">
        <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between">
          <div className="flex min-w-0 items-start gap-4">
            {avatarUrl ? (
              <img
                src={avatarUrl}
                alt={name}
                className="h-14 w-14 shrink-0 rounded-2xl border border-[var(--line)] object-cover shadow-xs"
              />
            ) : (
              <span className="flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl border border-[var(--line-2)] bg-[var(--accent-wash)] text-lg font-bold text-[var(--accent-ink)] shadow-xs">
                {initialsFallback}
              </span>
            )}

            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="font-serif-display truncate text-xl font-semibold tracking-tight text-[var(--ink)] sm:text-2xl">
                  {name}
                </h1>
                {handle && <span className="font-mono-code text-xs text-[var(--ink-3)]">@{handle}</span>}
                {badges ? <div className="flex flex-wrap items-center gap-1.5">{badges}</div> : null}
              </div>

              {subtitleText && (
                <p className="mt-1 text-xs leading-relaxed text-[var(--ink-2)]">{subtitleText}</p>
              )}

              {statusText && (
                <p className="mt-2 inline-flex items-center gap-1.5 text-xs text-[var(--ink-2)]">
                  <span
                    className={`h-2 w-2 rounded-full ${
                      statusTone === "ok" ? "bg-[var(--ok)]" : "bg-[var(--warn)]"
                    }`}
                    aria-hidden="true"
                  />
                  {statusText}
                </p>
              )}
            </div>
          </div>

          {Array.isArray(actions) ? (
            <div className="flex shrink-0 flex-wrap items-center gap-2">
              {actions.map((action) => (
                <button
                  key={action.label}
                  type="button"
                  onClick={() => onAction?.(action.label)}
                  className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 ${
                    ACTION_VARIANT[action.variant || "secondary"]
                  }`}
                >
                  {action.label}
                </button>
              ))}
            </div>
          ) : actions ? (
            <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>
          ) : null}
        </div>

        {/* Inline stats */}
        {stats.length > 0 && (
          <dl className="mt-4 flex flex-wrap gap-x-6 gap-y-2 border-t border-[var(--line)] pt-3.5">
            {stats.map((stat) => (
              <div key={stat.label} className="flex items-baseline gap-1.5">
                <dt className="tabular text-sm font-semibold text-[var(--ink)]">{stat.value}</dt>
                <dd className="text-[11px] text-[var(--ink-3)]">{stat.label}</dd>
              </div>
            ))}
          </dl>
        )}

        {/* Tabs */}
        {tabs.length > 0 && (
          <nav
            aria-label="页面分区"
            className="-mb-px mt-4 flex gap-1 overflow-x-auto border-b border-[var(--line)]"
          >
            {tabs.map((tab) => {
              const active = tab === (activeTab ?? tabs[0]);
              return (
                <button
                  key={tab}
                  type="button"
                  aria-current={active ? "page" : undefined}
                  onClick={() => onTabChange?.(tab)}
                  className={`whitespace-nowrap border-b-2 px-3 py-2 text-xs font-medium transition-colors focus-visible:outline-none ${
                    active
                      ? "border-[var(--accent)] text-[var(--ink)]"
                      : "border-transparent text-[var(--ink-3)] hover:text-[var(--ink)]"
                  }`}
                >
                  {tab}
                </button>
              );
            })}
          </nav>
        )}
      </div>
    </div>
  );
};

export default ProfileHeader;
