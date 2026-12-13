import React from "react";
import { UiIcon } from "./awesome-ui/UiIcon";
import type { ClientLink } from "../types/bootstrap";

export interface ClientImportTilesProps {
  links: ClientLink[];
  className?: string;
}

export const ClientImportTiles: React.FC<ClientImportTilesProps> = ({
  links,
  className = "",
}) => {
  if (!links || links.length === 0) return null;

  return (
    <div
      className={`deep-links grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3 ${className}`}
    >
      {links.map((link) => (
        <a
          key={link.key || `${link.name}-${link.href}`}
          href={link.href}
          className="group flex items-center justify-between gap-2 rounded-xl border border-[var(--line)] bg-[var(--surface)] px-3.5 py-2.5 text-xs font-semibold text-[var(--ink)] transition-all hover:-translate-y-0.5 hover:border-[var(--accent)] hover:shadow-xs hover:no-underline"
        >
          <span className="truncate">{link.name}</span>
          <UiIcon
            name="external-link"
            size={15}
            className="shrink-0 text-[var(--ink-3)] transition-colors group-hover:text-[var(--accent)]"
          />
        </a>
      ))}
    </div>
  );
};

export default ClientImportTiles;
