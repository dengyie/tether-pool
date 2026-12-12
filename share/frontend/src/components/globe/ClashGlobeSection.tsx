import React from "react";
import { SegmentedControl } from "../awesome-ui/SegmentedControl";
import { Tag } from "../awesome-ui/Tag";
import { UiIcon } from "../awesome-ui/UiIcon";
import {
  formatCoords,
  type ClashFocusZone,
  type MappedGlobeRegion,
  type PartitionedLandingRegions,
} from "./clashGeo";

export interface ClashGlobeSectionProps {
  partitioned: PartitionedLandingRegions;
  totalNodes: number;
  authed: boolean;
  focusZone: ClashFocusZone;
  activeRegion: MappedGlobeRegion | null;
  onZoneChange: (zone: ClashFocusZone) => void;
  onSelectRegion: (region: string) => void;
  asideSlot: React.ReactNode;
}

const FOCUS_OPTIONS: { value: ClashFocusZone; label: string }[] = [
  { value: "all", label: "全部地区" },
  { value: "apac", label: "亚太主力" },
  { value: "eu-us", label: "欧美节点" },
];

const PROTOCOL_FORMATS = ["clash", "singbox", "surge", "qx", "uri"] as const;

export const ClashGlobeSection: React.FC<ClashGlobeSectionProps> = ({
  partitioned,
  totalNodes,
  authed,
  focusZone,
  activeRegion,
  onZoneChange,
  onSelectRegion,
  asideSlot,
}) => {
  const filteredRegions =
    focusZone === "all"
      ? partitioned.mapped
      : partitioned.mapped.filter((item) => item.meta.zone === focusZone);

  const handleZoneSelect = (val: string) => {
    const nextZone = (val === "apac" || val === "eu-us" ? val : "all") as ClashFocusZone;
    onZoneChange(nextZone);
  };

  return (
    <div
      data-globe-section
      className="mc-glass-stage relative overflow-hidden rounded-3xl border border-[var(--line-2)] bg-[var(--surface)]/55 p-6 shadow-[var(--shadow-lift)] sm:p-8"
    >
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-amber-500/45 to-transparent"
      />

      <div className="grid grid-cols-1 items-center gap-8 lg:grid-cols-[minmax(0,1.08fr)_minmax(280px,0.92fr)]">
        {/* Left Control, Filter & Clash Strategy Readout */}
        <div className="min-w-0 space-y-5">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <p className="font-mono-code text-[11px] font-semibold uppercase tracking-[0.16em] text-[var(--accent-ink)]">
                GLOBAL CLASH TOPOLOGY
              </p>
              <h3 className="font-serif-display mt-1 text-xl font-semibold tracking-tight text-[var(--ink)] sm:text-2xl">
                全球节点拓扑与区域调度
              </h3>
              <p className="mt-1 text-xs text-[var(--ink-2)]">
                共{" "}
                <strong className="tabular font-mono-code text-[var(--ink)]">
                  {totalNodes}
                </strong>{" "}
                个共享节点 ·{" "}
                <strong className="tabular font-mono-code text-[var(--ink)]">
                  {partitioned.mapped.length}
                </strong>{" "}
                个地理定位地区
                {partitioned.unmappedNodeCount > 0 && (
                  <span>
                    {" "}
                    （另有{" "}
                    <strong className="tabular font-mono-code text-[var(--ink)]">
                      {partitioned.unmappedNodeCount}
                    </strong>{" "}
                    个专线/通用节点）
                  </span>
                )}
              </p>
            </div>

            <SegmentedControl
              options={FOCUS_OPTIONS}
              value={focusZone}
              onChange={handleZoneSelect}
              variant="pill"
              size="sm"
              ariaLabel="选择地球聚焦区域"
            />
          </div>

          {/* Interactive Mapped Region Pills */}
          {filteredRegions.length > 0 ? (
            <div
              className="flex flex-wrap gap-2"
              role="group"
              aria-label="选择地理区域以聚焦地球"
            >
              {filteredRegions.map((item) => {
                const isSelected = activeRegion?.region === item.region;
                return (
                  <button
                    key={item.region}
                    type="button"
                    data-globe-region-btn={item.region}
                    aria-pressed={isSelected}
                    onClick={() => onSelectRegion(item.region)}
                    className={`inline-flex items-center gap-2 rounded-xl border px-3 py-1.5 text-xs font-medium transition-all ${
                      isSelected
                        ? "border-[var(--accent)] bg-[var(--accent-wash)] text-[var(--accent-ink)] ring-1 ring-[var(--accent)]/40"
                        : "border-[var(--line)] bg-[var(--paper)]/70 text-[var(--ink-2)] hover:border-[var(--line-2)] hover:text-[var(--ink)]"
                    }`}
                  >
                    <span className="font-mono-code text-[10px] font-semibold opacity-75">
                      {item.meta.code}
                    </span>
                    <span>{item.region}</span>
                    <span className="tabular font-mono-code rounded-md bg-[var(--surface)]/80 px-1.5 py-0.5 text-[10px] font-semibold text-[var(--ink)]">
                      {item.count}
                    </span>
                  </button>
                );
              })}
            </div>
          ) : (
            <p className="rounded-xl border border-[var(--line)] bg-[var(--paper)]/55 px-3.5 py-2.5 text-xs text-[var(--ink-3)]">
              当前筛选分组暂无已发布节点。
            </p>
          )}

          {/* Non-geo pool breakdown for 100% node count transparency */}
          {partitioned.unmapped.length > 0 && (
            <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--ink-3)]">
              <span>非地理标签分组：</span>
              {partitioned.unmapped.map((item) => (
                <Tag
                  key={item.region}
                  tone="neutral"
                  size="sm"
                  label={`${item.region} · ${item.count}`}
                />
              ))}
            </div>
          )}

          {/* Active Region Clash Strategy Readout */}
          {activeRegion && (
            <div
              data-globe-inspector
              aria-live="polite"
              className="mc-glass rounded-2xl border border-[var(--line)] bg-[var(--paper)]/72 p-4"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-[var(--accent-wash)] text-[var(--accent)]">
                    <UiIcon name="globe" size={14} />
                  </span>
                  <div>
                    <p className="text-sm font-semibold text-[var(--ink)]">
                      {activeRegion.region}
                      <span className="font-mono-code ml-2 text-[11px] font-normal text-[var(--ink-3)]">
                        {activeRegion.meta.code} ·{" "}
                        {formatCoords(activeRegion.meta.lon, activeRegion.meta.lat)}
                      </span>
                    </p>
                  </div>
                </div>
                <Tag tone="amber" size="sm" label={`${activeRegion.count} 个可用节点`} />
              </div>

              <p className="mt-2.5 text-xs leading-relaxed text-[var(--ink-2)]">
                {activeRegion.meta.policyHint}
              </p>

              <div className="mt-3 space-y-1.5">
                <div className="flex items-center justify-between text-[11px] text-[var(--ink-2)]">
                  <span>全节点池占比</span>
                  <span className="tabular font-mono-code font-semibold text-[var(--ink)]">
                    {activeRegion.sharePct}%
                  </span>
                </div>
                <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-2)]">
                  <div
                    className="h-full rounded-full bg-[var(--accent)] transition-all duration-300"
                    style={{ width: `${activeRegion.sharePct}%` }}
                  />
                </div>
              </div>

              <div className="mt-3.5 flex flex-wrap items-center justify-between gap-2 border-t border-[var(--line)] pt-3">
                <div className="flex flex-wrap items-center gap-1">
                  <span className="text-[11px] text-[var(--ink-3)]">兼容导出：</span>
                  {PROTOCOL_FORMATS.map((fmt) => (
                    <span
                      key={fmt}
                      className="font-mono-code rounded border border-[var(--line)] bg-[var(--surface)]/75 px-1.5 py-0.5 text-[10px] text-[var(--ink-2)]"
                    >
                      ?fmt={fmt}
                    </span>
                  ))}
                </div>

                <a
                  href={
                    authed
                      ? `/nodes?q=${encodeURIComponent(activeRegion.region)}`
                      : "/login"
                  }
                  className="inline-flex items-center gap-1 text-xs font-semibold text-[var(--accent-ink)] hover:underline"
                >
                  <span>{authed ? "查看实时节点延迟" : "登录查看实时延迟"}</span>
                  <UiIcon name="arrow-right" size={12} />
                </a>
              </div>
            </div>
          )}
        </div>

        {/* Right Live Subscription Topology Console Card */}
        <div className="min-w-0 w-full">{asideSlot}</div>
      </div>
    </div>
  );
};

export default ClashGlobeSection;
