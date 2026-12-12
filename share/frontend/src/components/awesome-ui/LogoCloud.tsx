// Source: awesome-ui v3.19.0 llms.txt #233
/**
 * LogoCloud - "Trusted by" customer logo wall: optional kicker line, a
 * responsive grid of grayscale logo tiles (name or image), hover restores
 * color emphasis (logo cloud social proof pattern).
 */
import React from "react";

export interface LogoItem {
  name: string;
  src?: string;
}

export interface LogoCloudProps {
  kicker?: string;
  logos?: LogoItem[];
  className?: string;
}

export const LogoCloud: React.FC<LogoCloudProps> = ({
  kicker,
  logos = [],
  className = "",
}) => {
  const list = Array.isArray(logos) ? logos : [];
  if (list.length === 0) return null;

  return (
    <div data-logocloud className={`w-full rounded-2xl border border-[var(--line)] bg-[var(--surface-2)]/55 mc-glass-card p-6 shadow-[var(--shadow)] ${className}`}>
      {kicker ? <p data-logocloud-kicker className="mb-4 text-center text-xs font-semibold uppercase tracking-widest text-[var(--ink-3)]">{kicker}</p> : null}
      <div data-logocloud-grid className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        {list.map((logo) => (
          <div key={logo.name} data-logocloud-item={logo.name} className="group flex h-13 items-center justify-center rounded-xl border border-[var(--line)] bg-[var(--surface)] px-4 transition-colors hover:border-[var(--accent)]/50">
            {logo.src ? (
              <img src={logo.src} alt={logo.name || "logo"} loading="lazy" className="max-h-7 w-auto object-contain" />
            ) : (
              <span data-logocloud-name={logo.name} className="text-xs font-semibold tracking-tight text-[var(--ink-2)] transition-colors group-hover:text-[var(--ink)] sm:text-sm">{logo.name}</span>
            )}
          </div>
        ))}
      </div>
    </div>
  );
};

export default LogoCloud;
