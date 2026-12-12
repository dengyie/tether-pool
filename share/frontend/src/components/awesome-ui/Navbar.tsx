// Source: awesome-ui v3.19.0 llms.txt #64
import React from "react";
import { UiIcon, type UiIconName } from "./UiIcon";

export interface NavbarLink {
  id?: string;
  label: string;
  href?: string;
  icon?: UiIconName;
  badge?: string | number;
}

export interface NavbarMenu {
  id: string;
  label: string;
  columns: { heading?: string; links: NavbarLink[] }[];
}

export interface NavbarProps {
  brand: string;
  brandHref?: string;
  brandNode?: React.ReactNode;
  links?: NavbarLink[];
  menus?: NavbarMenu[];
  activeHref?: string;
  ctaText?: string;
  ctaHref?: string;
  onCtaClick?: () => void;
  rightSlot?: React.ReactNode;
  className?: string;
}

const Chevron: React.FC<{ open: boolean }> = ({ open }) => (
  <UiIcon
    name="chevron-down"
    size={12}
    className={`shrink-0 text-[var(--ink-3)] transition-transform duration-200 ${open ? "rotate-180" : ""}`}
  />
);

export const Navbar: React.FC<NavbarProps> = ({
  brand,
  brandHref = "/",
  brandNode,
  links = [],
  menus = [],
  activeHref,
  ctaText,
  ctaHref,
  onCtaClick,
  rightSlot,
  className = "",
}) => {
  const [openMenu, setOpenMenu] = React.useState<string | null>(null);
  const rootRef = React.useRef<HTMLDivElement | null>(null);

  React.useEffect(() => {
    const onDocMouseDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) setOpenMenu(null);
    };
    const onDocKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpenMenu(null);
    };
    document.addEventListener("mousedown", onDocMouseDown);
    document.addEventListener("keydown", onDocKeyDown);
    return () => {
      document.removeEventListener("mousedown", onDocMouseDown);
      document.removeEventListener("keydown", onDocKeyDown);
    };
  }, []);

  return (
    <div ref={rootRef} className={`relative ${className}`}>
      <nav className="border-b border-[var(--line)] bg-[var(--surface)]/70 mc-glass-chrome">
        <div className="mx-auto flex max-w-[1080px] items-center gap-4 px-4 py-3 sm:gap-6 sm:px-8">
          {brandNode ?? (
            <a
              href={brandHref}
              className="text-sm font-bold tracking-tight text-[var(--ink)] hover:no-underline"
            >
              {brand}
            </a>
          )}

          <div className="hidden items-center gap-1 md:flex">
            {menus.map((menu) => {
              const open = openMenu === menu.id;
              return (
                <div key={menu.id} className="relative">
                  <button
                    type="button"
                    aria-expanded={open}
                    aria-haspopup="true"
                    onClick={() => setOpenMenu(open ? null : menu.id)}
                    className={`inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)] ${
                      open
                        ? "bg-[var(--surface-2)] text-[var(--ink)]"
                        : "text-[var(--ink-2)] hover:bg-[var(--surface-2)]/70 hover:text-[var(--ink)]"
                    }`}
                  >
                    {menu.label}
                    <Chevron open={open} />
                  </button>
                  {open && (
                    <div className="absolute left-0 top-full z-30 mt-2 flex gap-6 rounded-2xl border border-[var(--line)] bg-[var(--surface-opaque)] mc-glass-strong p-4 shadow-[var(--shadow-lift)]">
                      {menu.columns.map((column, columnIndex) => (
                        <div key={column.heading ?? columnIndex} className="min-w-36 space-y-1">
                          {column.heading && (
                            <p className="px-2 pb-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--ink-3)]">
                              {column.heading}
                            </p>
                          )}
                          {column.links.map((link) => (
                            <a
                              key={link.id ?? link.label}
                              href={link.href ?? "#"}
                              className="flex items-center gap-2 rounded-lg px-2 py-1.5 text-xs text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)] hover:no-underline"
                            >
                              {link.icon && (
                                <UiIcon name={link.icon} size={13} className="shrink-0 text-[var(--ink-3)]" />
                              )}
                              <span className="flex-1">{link.label}</span>
                              {link.badge != null && (
                                <span className="rounded-full bg-[var(--accent-wash)] px-1.5 py-0.5 text-[9.5px] font-semibold text-[var(--accent-ink)]">
                                  {link.badge}
                                </span>
                              )}
                            </a>
                          ))}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
            {links.map((link) => {
              const isActive = Boolean(activeHref && link.href === activeHref);
              return (
                <a
                  key={link.id ?? link.label}
                  href={link.href ?? "#"}
                  className={`rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors hover:no-underline ${
                    isActive
                      ? "bg-[var(--accent-wash)] font-semibold text-[var(--accent-ink)]"
                      : "text-[var(--ink-2)] hover:bg-[var(--surface-2)]/70 hover:text-[var(--ink)]"
                  }`}
                >
                  {link.label}
                </a>
              );
            })}
          </div>

          <div className="ml-auto flex items-center gap-2">
            {rightSlot}
            {ctaText &&
              (ctaHref ? (
                <a
                  href={ctaHref}
                  onClick={onCtaClick}
                  className="inline-flex items-center rounded-xl bg-[var(--accent)] px-3.5 py-1.5 text-xs font-semibold text-[var(--accent-fg)] transition-colors hover:bg-[var(--accent-hover)] hover:no-underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
                >
                  {ctaText}
                </a>
              ) : (
                <button
                  type="button"
                  onClick={onCtaClick}
                  className="rounded-xl bg-[var(--accent)] px-3.5 py-1.5 text-xs font-semibold text-[var(--accent-fg)] transition-colors hover:bg-[var(--accent-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent)]"
                >
                  {ctaText}
                </button>
              ))}
          </div>
        </div>
      </nav>
    </div>
  );
};

export default Navbar;
