// 已查 awesome-ui v3.19.0 registry 无地球组件；针对 Clash 节点拓扑自研零依赖 Canvas 2D 3D 点阵地球
import React, { useEffect, useMemo, useRef, useState } from "react";
import { UiIcon } from "../awesome-ui/UiIcon";
import { ATLAS_HEIGHT, ATLAS_WIDTH, decodeWorldAtlas } from "./worldAtlasData";
import {
  buildClashRoutingArcs,
  createSphereCells,
  formatCoords,
  GLOBE_GRID,
  GLOBE_PITCH,
  GLOBE_RADIUS,
  GLOBE_SIZE,
  projectLatLon,
  sampleGreatCircleArc,
  shortestAngleDelta,
  type MappedGlobeRegion,
} from "./clashGeo";

export interface GlobeFocusTarget {
  lon: number;
  lat: number;
  nonce: number;
}

export interface ClashNodeGlobeProps {
  mappedRegions: MappedGlobeRegion[];
  selectedRegion: string | null;
  hoveredRegion: string | null;
  focusTarget?: GlobeFocusTarget | null;
  showArcs?: boolean;
  onSelect: (region: string) => void;
  onHover: (region: string | null) => void;
  onToggleArcs?: () => void;
  onResetView?: () => void;
  className?: string;
}

interface GlobePalette {
  sphereInner: string;
  sphereOuter: string;
  rimStroke: string;
  gridStroke: string;
  landDot: string;
  activeLand: string;
  selectedLand: string;
  beaconFill: string;
  beaconCore: string;
  beaconSelected: string;
  arcLine: string;
  arcActive: string;
  pulse: string;
  labelBg: string;
  labelBgActive: string;
  labelBorder: string;
  labelBorderActive: string;
  labelText: string;
  labelTextActive: string;
}

const DARK_PALETTE: GlobePalette = {
  sphereInner: "rgba(24, 20, 18, 0.78)",
  sphereOuter: "rgba(10, 10, 12, 0.88)",
  rimStroke: "rgba(245, 158, 11, 0.28)",
  gridStroke: "rgba(255, 226, 188, 0.08)",
  landDot: "rgba(235, 224, 206, 0.28)",
  activeLand: "#f59e0b",
  selectedLand: "#fde68a",
  beaconFill: "#fb923c",
  beaconCore: "#fff7ed",
  beaconSelected: "#fde047",
  arcLine: "rgba(245, 158, 11, 0.36)",
  arcActive: "rgba(253, 224, 71, 0.72)",
  pulse: "#fef08a",
  labelBg: "rgba(18, 17, 20, 0.82)",
  labelBgActive: "rgba(46, 27, 19, 0.92)",
  labelBorder: "rgba(255, 224, 184, 0.18)",
  labelBorderActive: "rgba(253, 224, 71, 0.65)",
  labelText: "#f3efe8",
  labelTextActive: "#fde68a",
};

const LIGHT_PALETTE: GlobePalette = {
  sphereInner: "rgba(255, 251, 244, 0.82)",
  sphereOuter: "rgba(236, 222, 200, 0.86)",
  rimStroke: "rgba(194, 65, 12, 0.28)",
  gridStroke: "rgba(120, 72, 32, 0.11)",
  landDot: "rgba(92, 66, 40, 0.28)",
  activeLand: "#c2410c",
  selectedLand: "#ea580c",
  beaconFill: "#c2410c",
  beaconCore: "#fff7ed",
  beaconSelected: "#f59e0b",
  arcLine: "rgba(194, 65, 12, 0.36)",
  arcActive: "rgba(234, 88, 12, 0.72)",
  pulse: "#f59e0b",
  labelBg: "rgba(255, 252, 246, 0.88)",
  labelBgActive: "rgba(253, 240, 231, 0.96)",
  labelBorder: "rgba(140, 102, 58, 0.24)",
  labelBorderActive: "rgba(194, 65, 12, 0.65)",
  labelText: "#1c1917",
  labelTextActive: "#9a3412",
};

const RAD = Math.PI / 180;

function readIsDarkTheme(): boolean {
  if (typeof document === "undefined") return false;
  const root = document.documentElement;
  if (root.dataset.resolvedTheme === "dark") return true;
  if (root.dataset.resolvedTheme === "light") return false;
  return root.classList.contains("dark");
}

function detectReducedMotion(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  );
}

export const ClashNodeGlobe: React.FC<ClashNodeGlobeProps> = ({
  mappedRegions,
  selectedRegion,
  hoveredRegion,
  focusTarget,
  showArcs = true,
  onSelect,
  onHover,
  onToggleArcs,
  onResetView,
  className = "",
}) => {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [paused, setPaused] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const [isDark, setIsDark] = useState<boolean>(readIsDarkTheme);

  const rotLonRef = useRef(110);
  const rotLatRef = useRef(20);
  const targetRef = useRef<{ lon: number; lat: number } | null>(null);
  const velLonRef = useRef(0);
  const draggingRef = useRef<{
    id: number;
    startX: number;
    startY: number;
    lon: number;
    lat: number;
    moved: boolean;
  } | null>(null);
  const hoveringRef = useRef(false);
  const hoverKeyRef = useRef<string | null>(null);
  const inViewRef = useRef(true);
  const paintRef = useRef<(now?: number) => void>(() => undefined);

  const selectedRef = useRef(selectedRegion);
  selectedRef.current = selectedRegion;
  const hoveredRef = useRef(hoveredRegion);
  hoveredRef.current = hoveredRegion;
  const showArcsRef = useRef(showArcs);
  showArcsRef.current = showArcs;
  const pausedRef = useRef(paused);
  pausedRef.current = paused;
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  const onHoverRef = useRef(onHover);
  onHoverRef.current = onHover;

  const sphereCells = useMemo(createSphereCells, []);
  const routingArcs = useMemo(() => buildClashRoutingArcs(mappedRegions), [mappedRegions]);

  // Trigger smooth camera glide when focusTarget updates cleanly
  useEffect(() => {
    if (!focusTarget) return;
    targetRef.current = {
      lon: focusTarget.lon,
      lat: Math.max(-24, Math.min(36, focusTarget.lat)),
    };
    velLonRef.current = 0;
    paintRef.current();
  }, [focusTarget]);

  // Observe global theme changes
  useEffect(() => {
    const sync = () => {
      setIsDark(readIsDarkTheme());
    };
    window.addEventListener("mango-connect-theme-change", sync);
    let observer: MutationObserver | null = null;
    if (typeof MutationObserver === "function") {
      observer = new MutationObserver(sync);
      observer.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ["class", "data-resolved-theme"],
      });
    }
    return () => {
      window.removeEventListener("mango-connect-theme-change", sync);
      observer?.disconnect();
    };
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    let ctx: CanvasRenderingContext2D | null = null;
    try {
      ctx = canvas.getContext("2d");
    } catch {
      ctx = null;
    }
    if (!ctx) {
      setUnavailable(true);
      return;
    }
    setUnavailable(false);

    const atlas = decodeWorldAtlas();
    const palette = isDark ? DARK_PALETTE : LIGHT_PALETTE;
    const regionByAtlasId = new Map<number, MappedGlobeRegion>();
    for (const item of mappedRegions) {
      if (item.meta.atlasId > 0) {
        regionByAtlasId.set(item.meta.atlasId, item);
      }
    }

    const hitGrid: (string | null)[] = new Array(GLOBE_GRID * GLOBE_GRID).fill(null);
    let beaconScreenPoints: { region: MappedGlobeRegion; x: number; y: number; r: number }[] = [];

    const maxDpr =
      typeof window !== "undefined" && window.innerWidth < 768
        ? 1.0
        : Math.min(typeof window !== "undefined" ? window.devicePixelRatio || 1 : 1, 1.5);
    const backingSize = Math.round(GLOBE_SIZE * maxDpr);
    if (canvas.width !== backingSize || canvas.height !== backingSize) {
      canvas.width = backingSize;
      canvas.height = backingSize;
    }

    const reducedMotion = detectReducedMotion();
    const minFrameMs = typeof window !== "undefined" && window.innerWidth < 768 ? 50 : 33;

    const draw = (now = performance.now()) => {
      if (!ctx) return;
      const cx = GLOBE_SIZE / 2;
      const cy = GLOBE_SIZE / 2;
      const globePxR = GLOBE_RADIUS * GLOBE_PITCH;
      const activeRegion = selectedRef.current;
      const hoverName = hoveredRef.current;

      ctx.save();
      ctx.setTransform(maxDpr, 0, 0, maxDpr, 0, 0);
      ctx.clearRect(0, 0, GLOBE_SIZE, GLOBE_SIZE);
      hitGrid.fill(null);
      beaconScreenPoints = [];

      // 1. Glass sphere base & outer atmospheric glow
      const haloGrad = ctx.createRadialGradient(cx, cy, globePxR * 0.72, cx, cy, globePxR * 1.12);
      haloGrad.addColorStop(0, "rgba(0,0,0,0)");
      haloGrad.addColorStop(0.75, palette.rimStroke);
      haloGrad.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = haloGrad;
      ctx.beginPath();
      ctx.arc(cx, cy, globePxR * 1.12, 0, Math.PI * 2);
      ctx.fill();

      const sphereGrad = ctx.createRadialGradient(
        cx - globePxR * 0.28,
        cy - globePxR * 0.28,
        globePxR * 0.12,
        cx,
        cy,
        globePxR
      );
      sphereGrad.addColorStop(0, palette.sphereInner);
      sphereGrad.addColorStop(1, palette.sphereOuter);
      ctx.fillStyle = sphereGrad;
      ctx.beginPath();
      ctx.arc(cx, cy, globePxR + 1, 0, Math.PI * 2);
      ctx.fill();

      ctx.strokeStyle = palette.rimStroke;
      ctx.lineWidth = 1.2;
      ctx.stroke();

      // 2. Crisp graticule latitude arcs
      ctx.strokeStyle = palette.gridStroke;
      ctx.lineWidth = 0.75;
      for (const latDeg of [-30, 0, 30, 60]) {
        ctx.beginPath();
        let started = false;
        for (let step = 0; step <= 48; step += 1) {
          const lonDeg = (step / 48) * 360 - 180;
          const pt = projectLatLon(lonDeg, latDeg, rotLonRef.current, rotLatRef.current);
          if (!pt.visible) {
            started = false;
            continue;
          }
          if (!started) {
            ctx.moveTo(pt.x, pt.y);
            started = true;
          } else {
            ctx.lineTo(pt.x, pt.y);
          }
        }
        ctx.stroke();
      }

      // 3. Dot-matrix Natural Earth countries on sphere
      const sinP = Math.sin(rotLatRef.current * RAD);
      const cosP = Math.cos(rotLatRef.current * RAD);
      const lonOffset = rotLonRef.current;

      for (const cell of sphereCells) {
        const clampedY = Math.max(-1, Math.min(1, cell.ny * cosP + cell.nz * sinP));
        const lat = Math.asin(clampedY) / RAD;
        const lon = lonOffset + Math.atan2(cell.nx, cell.nz * cosP - cell.ny * sinP) / RAD;

        const u = ((((lon + 180) % 360) + 360) % 360) / 360;
        const v = (90 - lat) / 180;
        const aCol = Math.min(ATLAS_WIDTH - 1, Math.max(0, Math.floor(u * ATLAS_WIDTH)));
        const aRow = Math.min(ATLAS_HEIGHT - 1, Math.max(0, Math.floor(v * ATLAS_HEIGHT)));
        const cls = atlas[aRow * ATLAS_WIDTH + aCol];
        if (cls === 0) continue;

        const mappedItem = regionByAtlasId.get(cls);
        if (mappedItem) {
          hitGrid[cell.row * GLOBE_GRID + cell.col] = mappedItem.region;
          const isSelected = mappedItem.region === activeRegion || mappedItem.region === hoverName;
          ctx.fillStyle = isSelected ? palette.selectedLand : palette.activeLand;
          ctx.globalAlpha = isSelected ? 0.95 : 0.45 + 0.45 * cell.shade;
          const sz = isSelected ? GLOBE_PITCH - 0.5 : GLOBE_PITCH - 1;
          ctx.fillRect(cell.x, cell.y, sz, sz);
        } else {
          ctx.fillStyle = palette.landDot;
          ctx.globalAlpha = cell.shade;
          ctx.fillRect(cell.x, cell.y, 1.8, 1.8);
        }
      }
      ctx.globalAlpha = 1;

      // 4. Clash 3D great-circle routing arcs & animated traffic pulses
      if (showArcsRef.current && routingArcs.length > 0) {
        const pulseBase = (now * 0.00028) % 1;
        for (const arc of routingArcs) {
          const pts = sampleGreatCircleArc(
            arc.from.meta.lon,
            arc.from.meta.lat,
            arc.to.meta.lon,
            arc.to.meta.lat,
            rotLonRef.current,
            rotLatRef.current,
            24,
            0.14
          );
          const isFocused =
            arc.to.region === activeRegion ||
            arc.from.region === activeRegion ||
            arc.to.region === hoverName;
          ctx.strokeStyle = isFocused ? palette.arcActive : palette.arcLine;
          ctx.lineWidth = isFocused ? 1.5 : 0.9;
          ctx.beginPath();
          let drawing = false;
          for (const p of pts) {
            if (p.z <= -0.04) {
              drawing = false;
              continue;
            }
            if (!drawing) {
              ctx.moveTo(p.x, p.y);
              drawing = true;
            } else {
              ctx.lineTo(p.x, p.y);
            }
          }
          ctx.stroke();

          if (!reducedMotion) {
            const pT = (pulseBase + arc.phase) % 1;
            const idx = Math.min(pts.length - 1, Math.floor(pT * (pts.length - 1)));
            const pulsePt = pts[idx];
            if (pulsePt && pulsePt.z > 0.02) {
              ctx.fillStyle = palette.pulse;
              ctx.beginPath();
              ctx.arc(pulsePt.x, pulsePt.y, isFocused ? 2.6 : 1.9, 0, Math.PI * 2);
              ctx.fill();
            }
          }
        }
      }

      // 5. Region hub beacons scaled by sqrt(nodeCount)
      const pulsePhase = reducedMotion ? 0 : (Math.sin(now * 0.0035) + 1) * 0.5;
      for (const item of mappedRegions) {
        const pt = projectLatLon(
          item.meta.lon,
          item.meta.lat,
          rotLonRef.current,
          rotLatRef.current
        );
        if (!pt.visible) continue;

        const isSelected = item.region === activeRegion || item.region === hoverName;
        const r = Math.min(5.6, Math.max(2.6, 1.9 + Math.sqrt(item.count) * 0.62));
        beaconScreenPoints.push({ region: item, x: pt.x, y: pt.y, r });

        // Soft volumetric ring
        ctx.strokeStyle = isSelected ? palette.beaconSelected : palette.beaconFill;
        ctx.globalAlpha = isSelected ? 0.55 + 0.3 * pulsePhase : 0.32;
        ctx.lineWidth = isSelected ? 1.5 : 1;
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, r + (isSelected ? 4.5 + pulsePhase * 2.5 : 2.5), 0, Math.PI * 2);
        ctx.stroke();

        // Outer beacon disc + bright center
        ctx.globalAlpha = 0.95;
        ctx.fillStyle = isSelected ? palette.beaconSelected : palette.beaconFill;
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, isSelected ? r + 0.8 : r, 0, Math.PI * 2);
        ctx.fill();

        ctx.fillStyle = palette.beaconCore;
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, Math.max(1.1, r * 0.38), 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.globalAlpha = 1;

      // 6. On-canvas collision-avoiding region pill callouts (focused + top front hubs)
      const labelCandidates = [...beaconScreenPoints].sort((a, b) => {
        const aFocus = a.region.region === activeRegion || a.region.region === hoverName ? 1 : 0;
        const bFocus = b.region.region === activeRegion || b.region.region === hoverName ? 1 : 0;
        if (aFocus !== bFocus) return bFocus - aFocus;
        return b.region.count - a.region.count;
      });
      const occupiedBoxes: { x0: number; y0: number; x1: number; y1: number }[] = [];
      let drawnLabels = 0;
      ctx.font = '600 10px ui-monospace, SFMono-Regular, Menlo, monospace';
      ctx.textBaseline = "middle";
      for (const b of labelCandidates) {
        if (drawnLabels >= 5) break;
        const isFocus = b.region.region === activeRegion || b.region.region === hoverName;
        const tagText = `${b.region.meta.code} ${b.region.count}`;
        const metrics = typeof ctx.measureText === "function" ? ctx.measureText(tagText) : { width: tagText.length * 6 };
        const boxW = Math.ceil(metrics.width) + 12;
        const boxH = 18;
        const placeRight = b.x < cx + 56;
        const rawX = placeRight ? b.x + b.r + 6 : b.x - b.r - 6 - boxW;
        const x0 = Math.max(6, Math.min(GLOBE_SIZE - boxW - 6, rawX));
        const y0 = Math.max(6, Math.min(GLOBE_SIZE - boxH - 6, b.y - boxH / 2));
        const x1 = x0 + boxW;
        const y1 = y0 + boxH;
        const overlaps = occupiedBoxes.some(
          (o) => !(x1 + 4 < o.x0 || x0 - 4 > o.x1 || y1 + 3 < o.y0 || y0 - 3 > o.y1)
        );
        if (overlaps) continue;
        occupiedBoxes.push({ x0, y0, x1, y1 });
        drawnLabels += 1;

        ctx.fillStyle = isFocus ? palette.labelBgActive : palette.labelBg;
        ctx.strokeStyle = isFocus ? palette.labelBorderActive : palette.labelBorder;
        ctx.lineWidth = 1;
        ctx.beginPath();
        const rad = 5;
        ctx.moveTo(x0 + rad, y0);
        ctx.lineTo(x1 - rad, y0);
        ctx.quadraticCurveTo(x1, y0, x1, y0 + rad);
        ctx.lineTo(x1, y1 - rad);
        ctx.quadraticCurveTo(x1, y1, x1 - rad, y1);
        ctx.lineTo(x0 + rad, y1);
        ctx.quadraticCurveTo(x0, y1, x0, y1 - rad);
        ctx.lineTo(x0, y0 + rad);
        ctx.quadraticCurveTo(x0, y0, x0 + rad, y0);
        ctx.closePath();
        ctx.fill();
        ctx.stroke();

        ctx.fillStyle = isFocus ? palette.labelTextActive : palette.labelText;
        ctx.fillText(tagText, x0 + 6, y0 + boxH / 2 + 0.5);
      }

      canvas.dataset.rotation = rotLonRef.current.toFixed(1);
      ctx.restore();
    };

    let raf = 0;
    let lastDraw = 0;

    const stopLoop = () => {
      cancelAnimationFrame(raf);
      raf = 0;
      lastDraw = 0;
    };

    const step = (now: number) => {
      if (lastDraw === 0) lastDraw = now;
      const elapsed = now - lastDraw;

      if (elapsed >= minFrameMs) {
        const dtSec = Math.min(0.08, elapsed / 1000);
        lastDraw = now - (elapsed % minFrameMs);

        if (targetRef.current) {
          const dLon = shortestAngleDelta(rotLonRef.current, targetRef.current.lon);
          const dLat = targetRef.current.lat - rotLatRef.current;
          if (Math.abs(dLon) < 0.35 && Math.abs(dLat) < 0.35) {
            rotLonRef.current = targetRef.current.lon;
            rotLatRef.current = targetRef.current.lat;
            targetRef.current = null;
          } else {
            rotLonRef.current += dLon * Math.min(1, dtSec * 6.5);
            rotLatRef.current += dLat * Math.min(1, dtSec * 6.5);
          }
        } else if (!draggingRef.current) {
          if (Math.abs(velLonRef.current) > 0.05) {
            rotLonRef.current = (rotLonRef.current + velLonRef.current * dtSec) % 360;
            velLonRef.current *= Math.pow(0.06, dtSec);
          } else if (!pausedRef.current && !hoveringRef.current && !reducedMotion) {
            rotLonRef.current = (rotLonRef.current + dtSec * 7.5) % 360;
          }
        }
        draw(now);
      }

      if (shouldAnimate()) {
        raf = requestAnimationFrame(step);
      } else {
        raf = 0;
      }
    };

    function shouldAnimate(): boolean {
      if (typeof document !== "undefined" && document.hidden) return false;
      if (!inViewRef.current) return false;
      if (draggingRef.current) return false;
      if (targetRef.current) return true;
      if (Math.abs(velLonRef.current) > 0.05) return true;
      if (reducedMotion || pausedRef.current) return false;
      return true;
    }

    const syncAnimation = () => {
      draw();
      if (shouldAnimate()) {
        if (raf === 0) {
          lastDraw = 0;
          raf = requestAnimationFrame(step);
        }
      } else {
        stopLoop();
      }
    };

    paintRef.current = syncAnimation;

    const pickRegionAt = (clientX: number, clientY: number): string | null => {
      const rect = canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return null;
      const px = ((clientX - rect.left) / rect.width) * GLOBE_SIZE;
      const py = ((clientY - rect.top) / rect.height) * GLOBE_SIZE;

      let best: { region: string; dist: number } | null = null;
      for (const b of beaconScreenPoints) {
        const d = Math.hypot(px - b.x, py - b.y);
        if (d <= 18 && (!best || d < best.dist)) {
          best = { region: b.region.region, dist: d };
        }
      }
      if (best) return best.region;

      const col = Math.floor(px / GLOBE_PITCH);
      const row = Math.floor(py / GLOBE_PITCH);
      if (col < 0 || col >= GLOBE_GRID || row < 0 || row >= GLOBE_GRID) return null;
      return hitGrid[row * GLOBE_GRID + col];
    };

    const setHoverRegion = (next: string | null) => {
      if (hoverKeyRef.current === next) return;
      hoverKeyRef.current = next;
      onHoverRef.current(next);
    };

    const onPointerEnter = (e: PointerEvent) => {
      if (e.pointerType === "touch") return;
      hoveringRef.current = true;
      syncAnimation();
    };

    const onPointerLeave = () => {
      hoveringRef.current = false;
      setHoverRegion(null);
      syncAnimation();
    };

    const onPointerDown = (e: PointerEvent) => {
      if (e.button !== 0 || !e.isPrimary) return;
      targetRef.current = null;
      velLonRef.current = 0;
      draggingRef.current = {
        id: e.pointerId,
        startX: e.clientX,
        startY: e.clientY,
        lon: rotLonRef.current,
        lat: rotLatRef.current,
        moved: false,
      };
      if (typeof canvas.setPointerCapture === "function") {
        try {
          canvas.setPointerCapture(e.pointerId);
        } catch {
          // Ignore synthetic pointer errors
        }
      }
      stopLoop();
    };

    const onPointerMove = (e: PointerEvent) => {
      const drag = draggingRef.current;
      if (!drag) {
        if (e.pointerType !== "touch") {
          setHoverRegion(pickRegionAt(e.clientX, e.clientY));
        }
        return;
      }
      if (drag.id !== e.pointerId) return;
      setHoverRegion(null);
      const dx = e.clientX - drag.startX;
      const dy = e.clientY - drag.startY;
      if (Math.hypot(dx, dy) > 4) drag.moved = true;
      const nextLon = drag.lon - dx * 0.45;
      const nextLat = Math.max(-24, Math.min(36, drag.lat + dy * 0.32));
      velLonRef.current = (nextLon - rotLonRef.current) * 8;
      rotLonRef.current = nextLon;
      rotLatRef.current = nextLat;
      draw();
    };

    const onPointerUp = (e: PointerEvent) => {
      const drag = draggingRef.current;
      if (!drag || drag.id !== e.pointerId) return;
      if (!drag.moved && e.type === "pointerup") {
        const picked = pickRegionAt(e.clientX, e.clientY);
        if (picked) {
          onSelectRef.current(picked);
        }
      }
      draggingRef.current = null;
      if (typeof canvas.hasPointerCapture === "function" && canvas.hasPointerCapture(e.pointerId)) {
        try {
          canvas.releasePointerCapture(e.pointerId);
        } catch {
          // Ignore
        }
      }
      syncAnimation();
    };

    let io: IntersectionObserver | null = null;
    if (typeof IntersectionObserver === "function") {
      io = new IntersectionObserver(([entry]) => {
        inViewRef.current = Boolean(entry?.isIntersecting);
        syncAnimation();
      });
      io.observe(canvas);
    }

    const stage = stageRef.current;
    stage?.addEventListener("pointerenter", onPointerEnter);
    stage?.addEventListener("pointerleave", onPointerLeave);
    canvas.addEventListener("pointerdown", onPointerDown);
    canvas.addEventListener("pointermove", onPointerMove);
    canvas.addEventListener("pointerup", onPointerUp);
    canvas.addEventListener("pointercancel", onPointerUp);
    document.addEventListener("visibilitychange", syncAnimation);

    syncAnimation();

    return () => {
      stopLoop();
      io?.disconnect();
      paintRef.current = () => undefined;
      stage?.removeEventListener("pointerenter", onPointerEnter);
      stage?.removeEventListener("pointerleave", onPointerLeave);
      canvas.removeEventListener("pointerdown", onPointerDown);
      canvas.removeEventListener("pointermove", onPointerMove);
      canvas.removeEventListener("pointerup", onPointerUp);
      canvas.removeEventListener("pointercancel", onPointerUp);
      document.removeEventListener("visibilitychange", syncAnimation);
    };
  }, [isDark, mappedRegions, routingArcs, sphereCells]);

  // Redraw cleanly when selected/hovered/arcs state changes without resetting animation loop
  useEffect(() => {
    paintRef.current();
  }, [selectedRegion, hoveredRegion, showArcs, paused]);

  const hoveredItem = useMemo(
    () => (hoveredRegion ? mappedRegions.find((r) => r.region === hoveredRegion) ?? null : null),
    [hoveredRegion, mappedRegions]
  );

  const rotateBy = (deltaLon: number) => {
    targetRef.current = {
      lon: rotLonRef.current + deltaLon,
      lat: rotLatRef.current,
    };
    paintRef.current();
  };

  return (
    <div data-clash-globe className={`flex flex-col items-center ${className}`}>
      <div
        ref={stageRef}
        data-clash-globe-stage
        className="relative flex w-full max-w-[360px] items-center justify-center"
      >
        <canvas
          ref={canvasRef}
          width={GLOBE_SIZE}
          height={GLOBE_SIZE}
          role="img"
          aria-label="Clash 全球节点拓扑 3D 点阵地球，支持拖拽旋转与点击选择地区"
          className="aspect-square w-full max-w-[340px] cursor-grab touch-pan-y select-none active:cursor-grabbing"
        />

        {hoveredItem && (
          <div
            data-globe-tooltip
            role="status"
            className="mc-glass-strong pointer-events-none absolute left-1/2 top-2 z-10 w-max max-w-[240px] -translate-x-1/2 rounded-xl border border-[var(--line-2)] bg-[var(--surface-opaque)] px-3 py-2 text-xs shadow-[var(--shadow-lift)]"
          >
            <div className="flex items-center gap-2">
              <span className="font-mono-code rounded bg-[var(--accent-wash)] px-1.5 py-0.5 text-[10px] font-semibold text-[var(--accent-ink)]">
                {hoveredItem.meta.code}
              </span>
              <span className="font-semibold text-[var(--ink)]">{hoveredItem.region}</span>
              <span className="tabular ml-auto font-mono-code font-semibold text-[var(--accent)]">
                {hoveredItem.count} 节点
              </span>
            </div>
            <p className="mt-1 text-[10px] text-[var(--ink-3)]">
              占比 {hoveredItem.sharePct}% · {formatCoords(hoveredItem.meta.lon, hoveredItem.meta.lat)}
            </p>
          </div>
        )}
      </div>

      {unavailable && (
        <p role="status" className="mt-2 text-xs text-[var(--ink-3)]">
          当前环境不支持 Canvas 2D 渲染，请通过左侧地区列表切换节点。
        </p>
      )}

      <div
        className="mt-3 inline-flex items-center gap-1 rounded-xl border border-[var(--line)] bg-[var(--surface)]/80 p-1 mc-glass"
        role="toolbar"
        aria-label="地球视角控制"
      >
        <button
          type="button"
          onClick={() => rotateBy(-32)}
          aria-label="向左旋转地球"
          title="向左旋转"
          className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)]"
        >
          <UiIcon name="chevron-left" size={14} />
        </button>

        <button
          type="button"
          onClick={() => setPaused((prev) => !prev)}
          aria-label={paused ? "继续自转" : "暂停自转"}
          aria-pressed={paused}
          title={paused ? "继续自转" : "暂停自转"}
          className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)]"
        >
          <UiIcon name={paused ? "play" : "pause"} size={13} />
        </button>

        <button
          type="button"
          onClick={() => rotateBy(32)}
          aria-label="向右旋转地球"
          title="向右旋转"
          className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)]"
        >
          <UiIcon name="chevron-right" size={14} />
        </button>

        {onToggleArcs && (
          <button
            type="button"
            onClick={onToggleArcs}
            aria-label={showArcs ? "隐藏路由连线" : "显示路由连线"}
            aria-pressed={showArcs}
            title={showArcs ? "隐藏路由连线" : "显示路由连线"}
            className={`inline-flex h-8 items-center gap-1 rounded-lg px-2.5 text-[11px] font-medium transition-colors ${
              showArcs
                ? "bg-[var(--accent-wash)] text-[var(--accent-ink)]"
                : "text-[var(--ink-3)] hover:bg-[var(--surface-2)] hover:text-[var(--ink)]"
            }`}
          >
            <UiIcon name="git-branch" size={13} />
            <span>航线</span>
          </button>
        )}

        {onResetView && (
          <button
            type="button"
            onClick={() => {
              targetRef.current = { lon: 112, lat: 20 };
              onResetView();
            }}
            aria-label="重置地球视角"
            title="重置视角"
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-[var(--ink-2)] transition-colors hover:bg-[var(--surface-2)] hover:text-[var(--ink)]"
          >
            <UiIcon name="refresh" size={13} />
          </button>
        )}
      </div>
    </div>
  );
};

export default ClashNodeGlobe;
