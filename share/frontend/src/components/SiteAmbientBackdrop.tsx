import React, { useEffect, useState } from "react";
import AmberEmbersBackdrop from "./awesome-ui/AmberEmbersBackdrop";
import { PointerRipples } from "./awesome-ui/PointerRipples";

export interface SiteAmbientBackdropProps {
  variant?: "hero" | "workspace";
}

function readIsDarkTheme(): boolean {
  if (typeof document === "undefined") return false;
  const root = document.documentElement;
  if (root.dataset.resolvedTheme === "dark") return true;
  if (root.dataset.resolvedTheme === "light") return false;
  return root.classList.contains("dark");
}

function detectLowPowerDevice(): boolean {
  if (typeof window === "undefined") return false;
  const narrow = window.innerWidth > 0 && window.innerWidth < 768;
  const coarse =
    typeof window.matchMedia === "function" &&
    window.matchMedia("(pointer: coarse)").matches;
  const lowCores =
    typeof navigator !== "undefined" &&
    typeof navigator.hardwareConcurrency === "number" &&
    navigator.hardwareConcurrency > 0 &&
    navigator.hardwareConcurrency <= 4;
  return narrow || coarse || lowCores;
}

export const SiteAmbientBackdrop: React.FC<SiteAmbientBackdropProps> = ({
  variant = "workspace",
}) => {
  const [isDark, setIsDark] = useState<boolean>(readIsDarkTheme);
  const [isLowPower] = useState<boolean>(detectLowPowerDevice);

  useEffect(() => {
    setIsDark(readIsDarkTheme());

    const syncTheme = () => {
      setIsDark(readIsDarkTheme());
    };

    window.addEventListener("mango-connect-theme-change", syncTheme);

    let observer: MutationObserver | null = null;
    if (typeof MutationObserver === "function") {
      observer = new MutationObserver(syncTheme);
      observer.observe(document.documentElement, {
        attributes: true,
        attributeFilter: ["class", "data-resolved-theme"],
      });
    }

    return () => {
      window.removeEventListener("mango-connect-theme-change", syncTheme);
      observer?.disconnect();
    };
  }, []);

  const isHero = variant === "hero";
  const emberDensity = isDark
    ? isHero
      ? isLowPower
        ? 44
        : 64
      : isLowPower
        ? 32
        : 48
    : isHero
      ? isLowPower
        ? 40
        : 60
      : isLowPower
        ? 30
        : 44;

  return (
    <div
      data-site-backdrop={variant}
      aria-hidden="true"
      className="mc-backdrop pointer-events-none fixed inset-0 z-0 overflow-hidden"
    >
      <AmberEmbersBackdrop
        className="!absolute inset-0 h-full w-full pointer-events-none"
        baseColor={isDark ? "#0a0a0c" : "#f4ebdc"}
        midColor={isDark ? "#1e1a14" : "#ebd9be"}
        bloomColor={isDark ? "#6c4d32" : "#d49650"}
        bloomOpacity={isDark ? 0.55 : 0.42}
        vignetteColor={isDark ? "rgba(0,0,0,0.58)" : "rgba(124,62,18,0.16)"}
        emberColor={isDark ? "#eab846" : "#d97706"}
        emberCoreColor={isDark ? undefined : "#fef08a"}
        emberBlend={isDark ? "lighter" : "source-over"}
        density={emberDensity}
        maxDpr={isLowPower ? 1.0 : 1.25}
        maxFps={isLowPower ? 24 : 32}
        speed={0.85}
        interactive
      />
      <PointerRipples
        className="!absolute inset-0 h-full w-full pointer-events-none"
        lightMode={!isDark}
        simResolution={isLowPower ? 96 : 128}
        dyeResolution={isLowPower ? 448 : 640}
        pressureIterations={isLowPower ? 12 : 16}
        maxPixelRatio={isLowPower ? 1.0 : 1.25}
        opacity={isDark ? (isHero ? 0.46 : 0.32) : isHero ? 0.5 : 0.36}
        colorIntensity={isDark ? (isHero ? 0.24 : 0.18) : isHero ? 0.34 : 0.26}
        colorSaturation={isDark ? 0.72 : 0.86}
        colorValue={isDark ? 1.0 : 0.85}
        splatRadius={isHero ? 0.23 : 0.2}
        densityDissipation={isDark ? 2.3 : 2.1}
        idleMs={isLowPower ? 2200 : 3200}
      />
      <div className="mc-hero-glow pointer-events-none absolute inset-0 opacity-40 dark:opacity-30" />
      <div className="mc-ambient-veil pointer-events-none absolute inset-0" />
    </div>
  );
};

export default SiteAmbientBackdrop;
