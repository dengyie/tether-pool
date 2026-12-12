export const THEME_STORAGE_KEY = "mango-connect-theme";

export type ThemeMode = "auto" | "light" | "dark";
export type ResolvedTheme = "light" | "dark";

const LIGHT_THEME_COLOR = "#f4ebdc";
const DARK_THEME_COLOR = "#0a0a0c";

let systemListenerBound = false;

export function getSystemPrefersDark(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-color-scheme: dark)").matches
  );
}

export function resolveThemeMode(mode: ThemeMode): ResolvedTheme {
  if (mode === "light" || mode === "dark") return mode;
  return getSystemPrefersDark() ? "dark" : "light";
}

export function readSavedThemeMode(storageKey: string = THEME_STORAGE_KEY): ThemeMode {
  if (typeof window === "undefined") return "auto";
  try {
    const raw = window.localStorage.getItem(storageKey);
    if (raw === "auto" || raw === "light" || raw === "dark") {
      return raw;
    }
  } catch {
    // Ignore storage quota/security errors
  }
  return "auto";
}

export function applyThemeMode(
  mode: ThemeMode,
  storageKey: string = THEME_STORAGE_KEY,
  persist = true
): ResolvedTheme {
  const resolved = resolveThemeMode(mode);

  if (typeof document !== "undefined") {
    const root = document.documentElement;
    root.dataset.theme = mode;
    root.dataset.resolvedTheme = resolved;
    root.style.colorScheme = resolved;
    root.classList.toggle("dark", resolved === "dark");

    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      meta.setAttribute("content", resolved === "dark" ? DARK_THEME_COLOR : LIGHT_THEME_COLOR);
    }
  }

  if (persist && typeof window !== "undefined") {
    try {
      window.localStorage.setItem(storageKey, mode);
    } catch {
      // Ignore storage quota/security errors
    }
  }

  if (typeof window !== "undefined") {
    window.dispatchEvent(
      new CustomEvent("mango-connect-theme-change", {
        detail: { mode, resolved },
      })
    );
  }

  return resolved;
}

export function initTheme(storageKey: string = THEME_STORAGE_KEY): ThemeMode {
  const saved = readSavedThemeMode(storageKey);
  applyThemeMode(saved, storageKey, false);

  if (
    !systemListenerBound &&
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function"
  ) {
    systemListenerBound = true;
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onSystemChange = () => {
      const current = readSavedThemeMode(storageKey);
      if (current === "auto") {
        applyThemeMode("auto", storageKey, false);
      }
    };
    if (typeof mq.addEventListener === "function") {
      mq.addEventListener("change", onSystemChange);
    } else if (typeof mq.addListener === "function") {
      mq.addListener(onSystemChange);
    }
  }

  return saved;
}
