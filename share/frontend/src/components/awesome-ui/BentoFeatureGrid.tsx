// Source: awesome-ui v3.19.0 llms.txt #232
/**
 * BentoFeatureGrid - Marketing bento grid: mixed-span feature tiles with
 * UiIcon / title / description and optional embedded media slot.
 */
import React from "react";
import { UiIcon, isUiIconName, type UiIconName } from "./UiIcon";

export interface BentoTile {
  id: string;
  title: string;
  description?: string;
  icon?: UiIconName | string;
  span?: 1 | 2 | 3;
  media?: string;
}

export interface BentoFeatureGridProps {
  title?: string;
  description?: string;
  tiles?: BentoTile[];
  className?: string;
  onTileClick?: (tile: BentoTile) => void;
}

const SPAN_CLASS: Record<number, string> = { 2: "sm:col-span-2", 3: "sm:col-span-3" };

export const BentoFeatureGrid: React.FC<BentoFeatureGridProps> = ({
  title,
  description,
  tiles = [],
  className = "",
  onTileClick,
}) => {
  const list = Array.isArray(tiles) ? tiles : [];
  if (list.length === 0) return null;

  return (
    <div
      data-bento-grid
      className={`w-full rounded-2xl border border-[var(--line)] bg-[var(--surface-2)]/55 mc-glass-card p-5 shadow-[var(--shadow)] sm:p-6 ${className}`}
    >
      {(title || description) && (
        <div data-bento-header className="mb-5 text-center">
          {title && (
            <p data-bento-heading className="font-serif-display text-xl font-semibold text-[var(--ink)]">
              {title}
            </p>
          )}
          {description && (
            <p data-bento-subtitle className="mt-1 text-xs leading-relaxed text-[var(--ink-2)] sm:text-sm">
              {description}
            </p>
          )}
        </div>
      )}
      <div data-bento-tiles className="grid grid-cols-1 gap-3.5 sm:grid-cols-3">
        {list.map((tile) => (
          <div
            key={tile.id}
            data-bento-tile={tile.id}
            onClick={onTileClick ? () => onTileClick(tile) : undefined}
            className={`group rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-5 transition-all hover:border-[var(--accent)]/60 hover:shadow-[var(--shadow-lift)] ${
              onTileClick ? "cursor-pointer" : ""
            } ${SPAN_CLASS[tile.span ?? 1] ?? ""}`}
          >
            {tile.icon ? (
              <div
                data-bento-icon={tile.id}
                aria-hidden="true"
                className="mb-3.5 flex h-9 w-9 items-center justify-center rounded-xl bg-[var(--accent-wash)] text-[var(--accent)]"
              >
                {isUiIconName(tile.icon) ? (
                  <UiIcon name={tile.icon} size={18} />
                ) : (
                  <UiIcon name="sparkles" size={18} />
                )}
              </div>
            ) : null}
            <p data-bento-title={tile.title} className="text-sm font-semibold text-[var(--ink)]">
              {tile.title}
            </p>
            <p data-bento-description={tile.id} className="mt-1.5 text-xs leading-relaxed text-[var(--ink-2)]">
              {tile.description || ""}
            </p>
            {tile.media ? (
              <div data-bento-media={tile.id} className="mt-3 overflow-hidden rounded-xl border border-[var(--line)]">
                <img src={tile.media} alt="" loading="lazy" className="h-28 w-full object-cover" />
              </div>
            ) : null}
          </div>
        ))}
      </div>
    </div>
  );
};

export default BentoFeatureGrid;
