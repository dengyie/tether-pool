import type { PageBootstrap } from "../types/bootstrap";

/**
 * Reads and parses the SSR-injected `<script id="mc-bootstrap" type="application/json">` payload.
 */
export function tryReadBootstrap(doc: Document = document): PageBootstrap | null {
  const el = doc.getElementById("mc-bootstrap");
  if (!el || !el.textContent) return null;
  try {
    return JSON.parse(el.textContent) as PageBootstrap;
  } catch {
    return null;
  }
}

/**
 * Reads the SSR bootstrap payload or throws a descriptive error if missing or malformed.
 */
export function readBootstrap(doc: Document = document): PageBootstrap {
  const el = doc.getElementById("mc-bootstrap");
  if (!el) {
    throw new Error("Missing #mc-bootstrap script element");
  }
  const raw = el.textContent?.trim();
  if (!raw) {
    throw new Error("Empty #mc-bootstrap payload");
  }
  return JSON.parse(raw) as PageBootstrap;
}
