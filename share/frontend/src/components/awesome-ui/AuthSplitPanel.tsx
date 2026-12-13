// Source: awesome-ui v3.19.0 llms.txt #129
import React from "react";

export interface AuthSplitPanelProps {
  media?: React.ReactNode;
  mediaSide?: "left" | "right";
  mediaTitle?: string;
  mediaSubtitle?: string;
  mediaBackground?: "tinted" | "cover" | "glass";
  footerLinks?: { label: string; href: string }[];
  children?: React.ReactNode;
  className?: string;
}

/**
 * AuthSplitPanel - two-column welcome/auth shell with a tinted brand panel or full-bleed backdrop beside the auth content.
 */
export default function AuthSplitPanel({
  media,
  mediaSide = "left",
  mediaTitle,
  mediaSubtitle,
  mediaBackground = "tinted",
  footerLinks = [],
  children,
  className = "",
}: AuthSplitPanelProps) {
  const isCover = mediaBackground === "cover";
  const isGlass = mediaBackground === "glass";

  const mediaPanel = (
    <div
      data-auth-media
      className={`relative hidden md:flex flex-col items-center justify-center overflow-hidden ${
        isCover
          ? "bg-stone-950"
          : isGlass
            ? "bg-transparent border-r border-[var(--line)]"
            : "bg-[var(--surface-2)]"
      }`}
    >
      {media}
      {isCover && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 z-[1] bg-gradient-to-t from-black/75 via-black/35 to-black/20"
        />
      )}
      {isGlass && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 z-[1] bg-gradient-to-br from-amber-500/12 via-transparent to-orange-950/20 dark:from-amber-400/10 dark:to-black/35"
        />
      )}
      {(mediaTitle || mediaSubtitle) && (
        <div className="relative z-10 flex flex-col items-center px-8 py-10 text-center">
          {mediaTitle ? (
            <p
              className={`font-serif-display text-2xl font-semibold tracking-tight sm:text-3xl ${
                isCover ? "text-white drop-shadow-sm" : "text-[var(--ink)]"
              }`}
            >
              {mediaTitle}
            </p>
          ) : null}
          {mediaSubtitle ? (
            <p
              className={`mt-2.5 max-w-xs text-sm leading-relaxed ${
                isCover ? "text-stone-200/90" : "text-[var(--ink-2)]"
              }`}
            >
              {mediaSubtitle}
            </p>
          ) : null}
        </div>
      )}
    </div>
  );

  return (
    <div data-auth-split className={`grid min-h-[480px] md:grid-cols-2 ${className}`}>
      {mediaSide === "left" ? mediaPanel : null}
      <div
        className={`flex flex-col justify-center px-6 py-10 sm:px-12 ${
          isGlass ? "bg-[var(--surface)]/82 mc-glass-strong" : "bg-[var(--surface)]"
        }`}
      >
        <div className="mx-auto w-full max-w-md">
          {children}
          {footerLinks.length ? (
            <div className="mt-8 flex flex-wrap justify-center gap-x-4 gap-y-1 text-xs text-[var(--accent-ink)]">
              {footerLinks.map((link) => (
                <a key={link.label} href={link.href} className="hover:underline">
                  {link.label}
                </a>
              ))}
            </div>
          ) : null}
        </div>
      </div>
      {mediaSide === "right" ? mediaPanel : null}
    </div>
  );
}
