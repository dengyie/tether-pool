// Source: awesome-ui v3.19.0 llms.txt #218
import React, { useRef, useState } from "react";

export interface SpotlightGlareCardProps {
  children?: React.ReactNode;
  /** Glare highlight intensity (0-1), default 0.45 */
  glareOpacity?: number;
  /** Glare gradient radius in percentage, default 55% */
  glareRadius?: number;
  /** Enable subtle 3D tilt transformation */
  enableTilt?: boolean;
  /** Max tilt degrees, default 5 */
  maxTilt?: number;
  className?: string;
  style?: React.CSSProperties;
  onClick?: (e: React.MouseEvent<HTMLDivElement>) => void;
}

// Sanitize numeric props: TS types are compile-time only, so a plain-JS
// caller could pass arbitrary strings that would land inside CSS values.
const numOr = (v: unknown, fallback: number, min = -Infinity, max = Infinity): number => {
  const n = typeof v === "number" ? v : Number.parseFloat(String(v));
  if (Number.isNaN(n)) return fallback;
  return Math.min(max, Math.max(min, n));
};

export const SpotlightGlareCard: React.FC<SpotlightGlareCardProps> = ({
  children,
  glareOpacity: glareOpacityProp = 0.45,
  glareRadius: glareRadiusProp = 55,
  enableTilt = false,
  maxTilt: maxTiltProp = 5,
  className = "",
  style,
  onClick,
}) => {
  const glareOpacity = numOr(glareOpacityProp, 0.45, 0, 1);
  const glareRadius = numOr(glareRadiusProp, 55, 0, 100);
  const maxTilt = numOr(maxTiltProp, 5, 0, 90);
  const cardRef = useRef<HTMLDivElement | null>(null);
  const [coords, setCoords] = useState<{ gx: string; gy: string; rx: number; ry: number; isHovered: boolean }>({
    gx: "50%",
    gy: "50%",
    rx: 0,
    ry: 0,
    isHovered: false,
  });

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const card = cardRef.current;
    if (!card) return;
    const rect = card.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;

    const gxPercent = (x / rect.width) * 100;
    const gyPercent = (y / rect.height) * 100;

    let rx = 0;
    let ry = 0;
    if (enableTilt) {
      const centerX = rect.width / 2;
      const centerY = rect.height / 2;
      ry = ((x - centerX) / centerX) * maxTilt;
      rx = -((y - centerY) / centerY) * maxTilt;
    }

    setCoords({
      gx: `${gxPercent.toFixed(1)}%`,
      gy: `${gyPercent.toFixed(1)}%`,
      rx,
      ry,
      isHovered: true,
    });
  };

  const handlePointerLeave = () => {
    setCoords((prev) => ({
      ...prev,
      rx: 0,
      ry: 0,
      isHovered: false,
    }));
  };

  return (
    <div
      ref={cardRef}
      onPointerMove={handlePointerMove}
      onPointerLeave={handlePointerLeave}
      onClick={onClick}
      style={{
        ...style,
        transform: enableTilt && coords.isHovered
          ? `perspective(1000px) rotateX(${coords.rx}deg) rotateY(${coords.ry}deg) translateY(-2px)`
          : undefined,
        transition: coords.isHovered ? "transform 0.1s ease-out" : "transform 0.4s cubic-bezier(0.22, 1, 0.36, 1)",
      }}
      className={`group relative overflow-hidden rounded-2xl bg-[var(--surface)] mc-glass-card border border-[var(--line)] text-[var(--ink)] shadow-[var(--shadow)] transition-shadow duration-300 hover:shadow-[var(--shadow-lift)] select-none ${className}`}
    >
      {/* Specular glare reflection layer */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 z-10 transition-opacity duration-300"
        style={{
          opacity: coords.isHovered ? glareOpacity : 0,
          background: `radial-gradient(circle at ${coords.gx} ${coords.gy}, rgba(255,238,210,0.72) 0%, rgba(245,158,11,0.16) 34%, transparent ${glareRadius}%)`,
          mixBlendMode: "overlay",
        }}
      />

      {/* Content wrapper */}
      <div className="relative z-0 h-full w-full">{children}</div>
    </div>
  );
};
