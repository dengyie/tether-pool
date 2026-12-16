import React from "react";
import "./styles/app.css";
import { readBootstrap } from "./lib/bootstrap";
import { mountBootstrapApp } from "./lib/bootstrapMount";
import { initTheme } from "./lib/theme";
import type { PageBootstrap } from "./types/bootstrap";

initTheme();

async function loadPageNode(bootstrap: PageBootstrap): Promise<React.ReactNode> {
  switch (bootstrap.page) {
    case "landing": {
      const { default: Page } = await import("./pages/LandingPage");
      return <Page data={bootstrap} />;
    }
    case "login": {
      const { default: Page } = await import("./pages/LoginPage");
      return <Page data={bootstrap} />;
    }
    case "dashboard": {
      const { default: Page } = await import("./pages/DashboardPage");
      return <Page data={bootstrap} />;
    }
    case "reveal": {
      const { default: Page } = await import("./pages/RevealPage");
      return <Page data={bootstrap} />;
    }
    case "usage": {
      const { default: Page } = await import("./pages/UsagePage");
      return <Page data={bootstrap} />;
    }
    case "nodes": {
      const { default: Page } = await import("./pages/NodesPage");
      return <Page data={bootstrap} />;
    }
    case "clients": {
      const { default: Page } = await import("./pages/ClientsPage");
      return <Page data={bootstrap} />;
    }
    case "docs": {
      const { default: Page } = await import("./pages/DocsPage");
      return <Page data={bootstrap} />;
    }
    case "admin": {
      const { default: Page } = await import("./pages/AdminPage");
      return <Page data={bootstrap} />;
    }
    case "audit": {
      const { default: Page } = await import("./pages/AuditPage");
      return <Page data={bootstrap} />;
    }
    case "ippool": {
      const { default: Page } = await import("./pages/IpPoolPage");
      return <Page data={bootstrap} />;
    }
    case "ippool-public": {
      const { default: Page } = await import("./pages/IpPoolPublicPage");
      return <Page data={bootstrap} />;
    }
    default: {
      const exhaustive: never = bootstrap;
      return (
        <div className="p-8 text-sm text-[var(--ink-2)]">
          未知页面类型：{String((exhaustive as { page?: string }).page || "")}
        </div>
      );
    }
  }
}

function bootstrapApp(): void {
  const rootEl = document.getElementById("mc-root");
  if (!rootEl) return;
  void mountBootstrapApp(rootEl, () => readBootstrap(document), loadPageNode);
}

bootstrapApp();
