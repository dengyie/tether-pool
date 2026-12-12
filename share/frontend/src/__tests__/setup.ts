import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

const noop = () => undefined;

function installPolyfills(): void {
  if (typeof window !== "undefined") {
    if (typeof window.matchMedia !== "function") {
      Object.defineProperty(window, "matchMedia", {
        writable: true,
        configurable: true,
        value: (query: string): MediaQueryList =>
          ({
            matches: false,
            media: query,
            onchange: null,
            addListener: noop,
            removeListener: noop,
            addEventListener: noop,
            removeEventListener: noop,
            dispatchEvent: () => false,
          }) as MediaQueryList,
      });
    }

    if (typeof window.scrollTo !== "function") {
      Object.defineProperty(window, "scrollTo", {
        writable: true,
        configurable: true,
        value: noop,
      });
    }
  }

  if (typeof globalThis.IntersectionObserver === "undefined") {
    class MockIntersectionObserver implements IntersectionObserver {
      readonly root: Element | Document | null = null;
      readonly rootMargin: string = "0px";
      readonly thresholds: ReadonlyArray<number> = [0];
      private readonly callback: IntersectionObserverCallback;

      constructor(callback: IntersectionObserverCallback) {
        this.callback = callback;
      }

      observe = (target: Element): void => {
        this.callback(
          [{ isIntersecting: true, target } as IntersectionObserverEntry],
          this
        );
      };

      unobserve = noop;
      disconnect = noop;
      takeRecords = (): IntersectionObserverEntry[] => [];
    }

    Object.defineProperty(globalThis, "IntersectionObserver", {
      writable: true,
      configurable: true,
      value: MockIntersectionObserver,
    });
  }

  if (typeof globalThis.ResizeObserver === "undefined") {
    class MockResizeObserver implements ResizeObserver {
      observe = noop;
      unobserve = noop;
      disconnect = noop;
    }

    Object.defineProperty(globalThis, "ResizeObserver", {
      writable: true,
      configurable: true,
      value: MockResizeObserver,
    });
  }

  if (typeof HTMLCanvasElement !== "undefined") {
    Object.defineProperty(HTMLCanvasElement.prototype, "getContext", {
      writable: true,
      configurable: true,
      value: () => null,
    });
  }

  if (typeof HTMLFormElement !== "undefined") {
    Object.defineProperty(HTMLFormElement.prototype, "submit", {
      writable: true,
      configurable: true,
      value: noop,
    });
  }
}

installPolyfills();

// Ensure clean DOM and reset document theme attributes after every test.
afterEach(() => {
  cleanup();
  localStorage.clear();
  document.documentElement.className = "";
  delete document.documentElement.dataset.theme;
  delete document.documentElement.dataset.resolvedTheme;
  document.documentElement.style.colorScheme = "";
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
