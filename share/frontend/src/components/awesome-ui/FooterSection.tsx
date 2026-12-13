// Source: awesome-ui v3.19.0 llms.txt #51
import React from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export interface FooterLink {
  label: string;
  href?: string;
}

export interface FooterColumn {
  title: string;
  links: FooterLink[];
}

export interface FooterSectionProps {
  brand?: string;
  brandLogo?: string;
  tagline?: string;
  columns?: FooterColumn[];
  socials?: { label: string; href?: string; icon?: UiIconName }[];
  copyright?: string;
  onLinkClick?: (link: FooterLink) => void;
  className?: string;
}

export const FooterSection: React.FC<FooterSectionProps> = ({
  brand,
  brandLogo,
  tagline,
  columns = [],
  socials = [],
  copyright,
  onLinkClick,
  className = "",
}) => {
  return (
    <footer
      className={`border-t border-[var(--line)] bg-[var(--surface)]/65 mc-glass-chrome ${className}`}
    >
      <div className="mx-auto flex max-w-[1080px] flex-col gap-8 px-4 py-10 sm:px-8 md:flex-row md:gap-12">
        {(brand || tagline) && (
          <div className="md:w-64 md:shrink-0">
            {brand && (
              <div className="flex items-center gap-2.5">
                {brandLogo ? (
                  <img
                    src={brandLogo}
                    alt=""
                    width={28}
                    height={28}
                    decoding="async"
                    className="h-7 w-7 shrink-0 object-contain"
                  />
                ) : (
                  <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-[var(--accent)] text-[var(--accent-fg)]">
                    <UiIcon name="layers" size={15} />
                  </span>
                )}
                <span className="text-sm font-bold tracking-tight text-[var(--ink)]">{brand}</span>
              </div>
            )}
            {tagline && (
              <p className="mt-3 text-xs leading-relaxed text-[var(--ink-2)]">{tagline}</p>
            )}
          </div>
        )}

        {columns.length > 0 && (
          <div className="grid flex-1 grid-cols-2 gap-6 sm:grid-cols-3">
            {columns.map((column) => (
              <div key={column.title}>
                <h3 className="text-[11px] font-semibold uppercase tracking-wider text-[var(--ink-3)]">
                  {column.title}
                </h3>
                <ul className="mt-3 space-y-2">
                  {column.links.map((link) => (
                    <li key={link.label}>
                      {link.href ? (
                        <a
                          href={link.href}
                          onClick={() => onLinkClick?.(link)}
                          className="rounded text-xs text-[var(--ink-2)] transition-colors hover:text-[var(--accent)] hover:no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
                        >
                          {link.label}
                        </a>
                      ) : (
                        <button
                          type="button"
                          onClick={() => onLinkClick?.(link)}
                          className="rounded text-xs text-[var(--ink-2)] transition-colors hover:text-[var(--accent)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
                        >
                          {link.label}
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="border-t border-[var(--line)]">
        <div className="mx-auto flex max-w-[1080px] flex-col items-center justify-between gap-3 px-4 py-4 sm:flex-row sm:px-8">
          <p className="text-[11px] text-[var(--ink-3)]">
            {copyright || `© ${new Date().getFullYear()} ${brand || ""}`.trim()}
          </p>
          {socials.length > 0 && (
            <ul className="flex items-center gap-1">
              {socials.map((social) => (
                <li key={social.label}>
                  {social.href ? (
                    <a
                      href={social.href}
                      aria-label={social.label}
                      title={social.label}
                      className="flex h-7 w-7 items-center justify-center rounded-md text-[var(--ink-3)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
                    >
                      <UiIcon name={social.icon || "globe"} size={14} />
                    </a>
                  ) : (
                    <button
                      type="button"
                      aria-label={social.label}
                      title={social.label}
                      className="flex h-7 w-7 items-center justify-center rounded-md text-[var(--ink-3)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
                    >
                      <UiIcon name={social.icon || "globe"} size={14} />
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </footer>
  );
};

export default FooterSection;
