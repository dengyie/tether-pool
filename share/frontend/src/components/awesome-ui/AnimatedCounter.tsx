// Source: awesome-ui v3.19.0 llms.txt #217
import React, { useEffect, useRef, useState } from "react";

export interface AnimatedCounterProps {
  /** Target final value to count up to */
  target: number;
  /** Initial starting value, default 0 */
  start?: number;
  /** Duration in milliseconds, default 1500 */
  duration?: number;
  /** Delay in milliseconds before animation starts, default 0 */
  delay?: number;
  /** Suffix string attached to the number (e.g. "+", "%", "k") */
  suffix?: string;
  /** Prefix string attached to the number (e.g. "$", "¥") */
  prefix?: string;
  className?: string;
  style?: React.CSSProperties;
}

const easeOutCubic = (t: number) => 1 - Math.pow(1 - t, 3);

export const AnimatedCounter: React.FC<AnimatedCounterProps> = ({
  target,
  start = 0,
  duration = 1500,
  delay = 0,
  suffix = "",
  prefix = "",
  className = "",
  style,
}) => {
  const [displayValue, setDisplayValue] = useState<number>(start);
  const elRef = useRef<HTMLSpanElement | null>(null);
  const animatedRef = useRef<boolean>(false);

  useEffect(() => {
    const el = elRef.current;
    if (!el) return;

    if (animatedRef.current) {
      setDisplayValue(target);
      return;
    }

    if (typeof IntersectionObserver === "undefined") {
      setDisplayValue(target);
      animatedRef.current = true;
      return;
    }

    // Respect prefers-reduced-motion: jump straight to the final value.
    if (
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    ) {
      setDisplayValue(target);
      animatedRef.current = true;
      return;
    }

    if (typeof el.getBoundingClientRect === "function") {
      const rect = el.getBoundingClientRect();
      if (rect.top > (window.innerHeight || 900) + 120) {
        animatedRef.current = true;
        setDisplayValue(target);
        return;
      }
    }

    let rafId = 0;
    let timeoutId: ReturnType<typeof setTimeout> | null = null;
    let fallbackId: ReturnType<typeof setTimeout> | null = null;
    let settled = false;

    const finish = () => {
      if (settled) return;
      settled = true;
      animatedRef.current = true;
      if (fallbackId) {
        clearTimeout(fallbackId);
        fallbackId = null;
      }
      setDisplayValue(target);
    };

    const startCounting = () => {
      if (animatedRef.current) return;
      animatedRef.current = true;
      timeoutId = setTimeout(() => {
        const startTime = performance.now();
        const range = target - start;

        const tick = (now: number) => {
          const elapsed = now - startTime;
          const progress = Math.min(1, Math.max(0, elapsed / duration));
          const current = Math.round(start + easeOutCubic(progress) * range);
          setDisplayValue(current);

          if (progress < 1) {
            rafId = requestAnimationFrame(tick);
          } else {
            finish();
          }
        };

        rafId = requestAnimationFrame(tick);
      }, delay);
    };

    const observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (animatedRef.current) return;
          if (entry.boundingClientRect && entry.boundingClientRect.bottom <= 0) {
            observer.unobserve(entry.target);
            finish();
            return;
          }
          if (!entry.isIntersecting) return;
          observer.unobserve(entry.target);
          startCounting();
        });
      },
      { threshold: 0.05, rootMargin: "120px 0px" }
    );

    observer.observe(el);

    fallbackId = setTimeout(() => {
      if (!settled) {
        observer.disconnect();
        if (timeoutId) clearTimeout(timeoutId);
        if (rafId) cancelAnimationFrame(rafId);
        finish();
      }
    }, Math.max(500, duration + delay + 250));

    return () => {
      observer.disconnect();
      if (timeoutId) clearTimeout(timeoutId);
      if (fallbackId) clearTimeout(fallbackId);
      if (rafId) cancelAnimationFrame(rafId);
    };
  }, [target, start, duration, delay]);

  return (
    <span
      ref={elRef}
      className={`font-mono tabular-nums select-none ${className}`}
      style={style}
    >
      {prefix}
      {displayValue}
      {suffix}
    </span>
  );
};
