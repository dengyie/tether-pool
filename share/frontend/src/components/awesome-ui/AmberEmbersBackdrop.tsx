// Source: awesome-ui v3.19.0 llms.txt #235
import React, { useEffect, useRef } from "react";

export interface AmberEmbersBackdropProps {
  /** Animation speed factor, default 1 */
  speed?: number;
  /** Number of floating embers, default 72 */
  density?: number;
  /** Base (top) CSS color, default #0d0d0d */
  baseColor?: string;
  /** Middle gradient CSS color, default #23241b */
  midColor?: string;
  /** Warm bloom / lower-field CSS color, default #6b5947 */
  bloomColor?: string;
  /** Bloom radial peak opacity (0-1), default 0.55 */
  bloomOpacity?: number;
  /** Vignette edge CSS color, default rgba(0,0,0,0.62) */
  vignetteColor?: string;
  /** Ember glow CSS color, default #e6b745 */
  emberColor?: string;
  /** Optional ember inner core CSS color for sunlit backgrounds */
  emberCoreColor?: string;
  /** Canvas blend mode for embers, default "lighter" */
  emberBlend?: GlobalCompositeOperation;
  /** Pointer parallax on the bloom, default false */
  interactive?: boolean;
  /** Freeze animation on a single frame, default false */
  paused?: boolean;
  /** Maximum devicePixelRatio cap (default 1.25) */
  maxDpr?: number;
  /** Target canvas repaint rate in FPS (default 32) */
  maxFps?: number;
  className?: string;
  style?: React.CSSProperties;
}

const numOr = (v: number | undefined, fallback: number, min: number, max: number) =>
  Number.isFinite(v) ? Math.min(max, Math.max(min, v as number)) : fallback;

const safeColor = (v: string | undefined, fallback: string) => {
  const s = (v ?? "").trim();
  if (/^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(s) || /^rgba?\(\s*[\d.%\s,]+\)$/i.test(s)) return s;
  return fallback;
};

const hexToRgb = (hex: string): [number, number, number] => {
  let h = hex.replace("#", "");
  if (h.length === 3) h = h.split("").map((c) => c + c).join("");
  const n = Number.parseInt(h, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
};

type Ember = {
  x: number; y: number; r: number; rise: number; sway: number;
  swayAmp: number; phase: number; twinkle: number; alpha: number;
};

const rand = (a: number, b: number) => a + Math.random() * (b - a);

const AmberEmbersBackdrop: React.FC<AmberEmbersBackdropProps> = ({
  speed = 1,
  density = 72,
  baseColor = "#0d0d0d",
  midColor = "#23241b",
  bloomColor = "#6b5947",
  bloomOpacity = 0.55,
  vignetteColor = "rgba(0,0,0,0.62)",
  emberColor = "#e6b745",
  emberCoreColor,
  emberBlend = "lighter",
  interactive = false,
  paused = false,
  maxDpr = 1.25,
  maxFps = 32,
  className = "",
  style,
}) => {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const spd = numOr(speed, 1, 0, 4);
    const count = Math.round(numOr(density, 72, 1, 220));
    const base = safeColor(baseColor, "#0d0d0d");
    const mid = safeColor(midColor, "#23241b");
    const bloom = safeColor(bloomColor, "#6b5947");
    const bloomAlpha = numOr(bloomOpacity, 0.55, 0, 1);
    const vignette = safeColor(vignetteColor, "rgba(0,0,0,0.62)");
    const ember = safeColor(emberColor, "#e6b745");
    const emberCore = emberCoreColor ? safeColor(emberCoreColor, ember) : ember;

    const sprite = document.createElement("canvas");
    const SP = 64;
    sprite.width = SP;
    sprite.height = SP;
    const sctx = sprite.getContext("2d");
    if (!sctx) return;
    const [cr, cg, cb] = hexToRgb(emberCore);
    const [er, eg, eb] = hexToRgb(ember);
    const sg = sctx.createRadialGradient(SP / 2, SP / 2, 0, SP / 2, SP / 2, SP / 2);
    sg.addColorStop(0, `rgba(${cr},${cg},${cb},1)`);
    sg.addColorStop(0.38, `rgba(${er},${eg},${eb},0.58)`);
    sg.addColorStop(1, `rgba(${er},${eg},${eb},0)`);
    sctx.fillStyle = sg;
    sctx.fillRect(0, 0, SP, SP);

    const embers: Ember[] = Array.from({ length: count }, () => ({
      x: rand(0, 1), y: rand(-0.1, 1.1), r: rand(1.5, 6.5),
      rise: rand(0.008, 0.032), sway: rand(0.002, 0.012),
      swayAmp: rand(0.004, 0.03), phase: rand(0, Math.PI * 2),
      twinkle: rand(0.5, 1.8), alpha: rand(0.35, 0.95),
    }));

    const dpr = Math.min(window.devicePixelRatio || 1, numOr(maxDpr, 1.25, 0.5, 2));
    const minFrameMs = 1000 / numOr(maxFps, 32, 10, 60);
    const [br, bg, bb] = hexToRgb(bloom);
    const bgCanvas = document.createElement("canvas");
    const bgCtx = bgCanvas.getContext("2d");
    const vgCanvas = document.createElement("canvas");
    const vgCtx = vgCanvas.getContext("2d");

    let W = 1;
    let H = 1;
    const pointer = { x: 0.5, y: 0.5, tx: 0.5, ty: 0.5 };

    const rebuildStaticLayers = () => {
      if (bgCtx) {
        if (bgCanvas.width !== W || bgCanvas.height !== H) {
          bgCanvas.width = W;
          bgCanvas.height = H;
        }
        const field = bgCtx.createLinearGradient(0, 0, 0, H);
        field.addColorStop(0, base);
        field.addColorStop(0.55, mid);
        field.addColorStop(1, bloom);
        bgCtx.fillStyle = field;
        bgCtx.fillRect(0, 0, W, H);
      }

      if (vgCtx) {
        if (vgCanvas.width !== W || vgCanvas.height !== H) {
          vgCanvas.width = W;
          vgCanvas.height = H;
        }
        vgCtx.clearRect(0, 0, W, H);
        const vg = vgCtx.createRadialGradient(
          W / 2, H * 0.45, Math.min(W, H) * 0.2,
          W / 2, H * 0.45, Math.max(W, H) * 0.78,
        );
        vg.addColorStop(0, "rgba(0,0,0,0)");
        vg.addColorStop(1, vignette);
        vgCtx.fillStyle = vg;
        vgCtx.fillRect(0, 0, W, H);
      }
    };

    const resize = () => {
      W = Math.max(1, Math.round((canvas.clientWidth || window.innerWidth) * dpr));
      H = Math.max(1, Math.round((canvas.clientHeight || window.innerHeight) * dpr));
      if (canvas.width !== W || canvas.height !== H) {
        canvas.width = W;
        canvas.height = H;
      }
      rebuildStaticLayers();
    };

    const drawField = (t: number) => {
      if (bgCtx && bgCanvas.width > 0 && bgCanvas.height > 0) {
        ctx.drawImage(bgCanvas, 0, 0);
      } else {
        const field = ctx.createLinearGradient(0, 0, 0, H);
        field.addColorStop(0, base);
        field.addColorStop(0.55, mid);
        field.addColorStop(1, bloom);
        ctx.fillStyle = field;
        ctx.fillRect(0, 0, W, H);
      }

      const bx = (0.5 + (pointer.x - 0.5) * 0.12) * W;
      const by = (0.92 + (pointer.y - 0.5) * 0.06) * H;
      const glow = ctx.createRadialGradient(bx, by, 0, bx, by, Math.max(W, H) * 0.8);
      glow.addColorStop(0, `rgba(${br},${bg},${bb},${bloomAlpha})`);
      glow.addColorStop(0.45, `rgba(${br},${bg},${bb},${(bloomAlpha * 0.34).toFixed(3)})`);
      glow.addColorStop(1, `rgba(${br},${bg},${bb},0)`);
      ctx.fillStyle = glow;
      ctx.fillRect(0, 0, W, H);

      ctx.globalCompositeOperation = emberBlend;
      for (const e of embers) {
        const ex = (e.x + Math.sin(t * e.sway + e.phase) * e.swayAmp) * W;
        const ey = e.y * H;
        const tw = 0.65 + 0.35 * Math.sin(t * e.twinkle + e.phase);
        const size = e.r * dpr * 6;
        ctx.globalAlpha = e.alpha * tw;
        ctx.drawImage(sprite, ex - size / 2, ey - size / 2, size, size);
      }
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = "source-over";

      if (vgCtx && vgCanvas.width > 0 && vgCanvas.height > 0) {
        ctx.drawImage(vgCanvas, 0, 0);
      } else {
        const vg = ctx.createRadialGradient(
          W / 2, H * 0.45, Math.min(W, H) * 0.2,
          W / 2, H * 0.45, Math.max(W, H) * 0.78,
        );
        vg.addColorStop(0, "rgba(0,0,0,0)");
        vg.addColorStop(1, vignette);
        ctx.fillStyle = vg;
        ctx.fillRect(0, 0, W, H);
      }
    };

    const reduced =
      typeof window.matchMedia === "function"
        ? window.matchMedia("(prefers-reduced-motion: reduce)").matches
        : false;

    let raf = 0;
    let bootRaf = 0;
    let last = 0;
    let t = 0;
    const stopped = paused;

    const frame = (now: number) => {
      if (stopped) return;
      const elapsed = now - last;
      if (elapsed >= minFrameMs) {
        const dt = Math.min(0.08, elapsed / 1000);
        last = now - (elapsed % minFrameMs);
        t += dt * spd;
        pointer.x += (pointer.tx - pointer.x) * 0.05;
        pointer.y += (pointer.ty - pointer.y) * 0.05;
        for (const e of embers) {
          e.y -= e.rise * dt * spd;
          if (e.y < -0.1) { e.y = 1.1; e.x = Math.random(); }
        }
        drawField(t);
      }
      raf = requestAnimationFrame(frame);
    };

    const start = () => {
      if (stopped) return;
      last = performance.now();
      if (reduced) drawField(t);
      else { cancelAnimationFrame(raf); raf = requestAnimationFrame(frame); }
    };
    const stop = () => {
      cancelAnimationFrame(bootRaf);
      bootRaf = 0;
      cancelAnimationFrame(raf);
      raf = 0;
    };
    const onVisibility = () => { if (document.hidden) stop(); else start(); };
    const onResize = () => { resize(); if (stopped || reduced) drawField(t); };
    const onPointerMove = (e: PointerEvent) => {
      if (!interactive) return;
      const rect = canvas.getBoundingClientRect();
      pointer.tx = (e.clientX - rect.left) / (rect.width || 1);
      pointer.ty = (e.clientY - rect.top) / (rect.height || 1);
    };

    resize();
    if (interactive) window.addEventListener("pointermove", onPointerMove, { passive: true });
    window.addEventListener("resize", onResize);
    document.addEventListener("visibilitychange", onVisibility);
    bootRaf = requestAnimationFrame(start);

    return () => {
      stop();
      if (interactive) window.removeEventListener("pointermove", onPointerMove);
      window.removeEventListener("resize", onResize);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [
    speed,
    density,
    baseColor,
    midColor,
    bloomColor,
    bloomOpacity,
    vignetteColor,
    emberColor,
    emberCoreColor,
    emberBlend,
    interactive,
    paused,
    maxDpr,
    maxFps,
  ]);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      className={`fixed inset-0 pointer-events-none w-full h-full z-0 ${className}`}
      style={style}
    />
  );
};

export default AmberEmbersBackdrop;
