import React from "react";
import { createRoot } from "react-dom/client";
import { AppErrorBoundary, PageLoadErrorCard } from "../components/AppErrorBoundary";
import type { PageBootstrap } from "../types/bootstrap";

function renderDomFallback(rootEl: HTMLElement, message: string): void {
  rootEl.textContent = "";
  const doc = rootEl.ownerDocument;
  const wrap = doc.createElement("div");
  wrap.className = "flex min-h-screen items-center justify-center p-6";

  const card = doc.createElement("div");
  card.className = "w-full max-w-md rounded-2xl border p-6 shadow-sm";

  const h1 = doc.createElement("h1");
  h1.className = "text-lg font-semibold";
  h1.textContent = "页面加载失败";

  const p = doc.createElement("p");
  p.className = "mt-2 text-xs leading-relaxed";
  p.textContent = message;

  const actions = doc.createElement("div");
  actions.className = "mt-4 flex gap-2";

  const btn = doc.createElement("button");
  btn.type = "button";
  btn.textContent = "刷新重试";
  btn.addEventListener("click", () => window.location.reload());

  const home = doc.createElement("a");
  home.href = "/";
  home.textContent = "返回首页";

  actions.appendChild(btn);
  actions.appendChild(home);
  card.appendChild(h1);
  card.appendChild(p);
  card.appendChild(actions);
  wrap.appendChild(card);
  rootEl.appendChild(wrap);
}

/**
 * Mounts the target route chunk under AppErrorBoundary with fallback UI if dynamic loading fails.
 */
export async function mountBootstrapApp(
  rootEl: HTMLElement,
  readFn: () => PageBootstrap,
  loadFn: (bootstrap: PageBootstrap) => Promise<React.ReactNode>
): Promise<void> {
  const root = createRoot(rootEl);
  try {
    const bootstrap = readFn();
    const pageNode = await loadFn(bootstrap);
    root.render(
      <React.StrictMode>
        <AppErrorBoundary>{pageNode}</AppErrorBoundary>
      </React.StrictMode>
    );
  } catch (err) {
    const message =
      err instanceof Error && err.message ? err.message : "页面模块加载失败，请检查网络后重试";
    try {
      root.render(<PageLoadErrorCard message={message} />);
    } catch {
      renderDomFallback(rootEl, message);
    }
  }
}
