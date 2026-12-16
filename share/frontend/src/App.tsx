import React from "react";
import { AppErrorBoundary } from "./components/AppErrorBoundary";
import type { PageBootstrap } from "./types/bootstrap";
import LandingPage from "./pages/LandingPage";
import LoginPage from "./pages/LoginPage";
import DashboardPage from "./pages/DashboardPage";
import RevealPage from "./pages/RevealPage";
import UsagePage from "./pages/UsagePage";
import NodesPage from "./pages/NodesPage";
import ClientsPage from "./pages/ClientsPage";
import DocsPage from "./pages/DocsPage";
import AdminPage from "./pages/AdminPage";
import AuditPage from "./pages/AuditPage";
import IpPoolPage from "./pages/IpPoolPage";
import IpPoolPublicPage from "./pages/IpPoolPublicPage";

export interface AppProps {
  bootstrap: PageBootstrap;
}

function renderPage(bootstrap: PageBootstrap): React.ReactNode {
  switch (bootstrap.page) {
    case "landing":
      return <LandingPage data={bootstrap} />;
    case "login":
      return <LoginPage data={bootstrap} />;
    case "dashboard":
      return <DashboardPage data={bootstrap} />;
    case "reveal":
      return <RevealPage data={bootstrap} />;
    case "usage":
      return <UsagePage data={bootstrap} />;
    case "nodes":
      return <NodesPage data={bootstrap} />;
    case "clients":
      return <ClientsPage data={bootstrap} />;
    case "docs":
      return <DocsPage data={bootstrap} />;
    case "admin":
      return <AdminPage data={bootstrap} />;
    case "audit":
      return <AuditPage data={bootstrap} />;
    case "ippool":
      return <IpPoolPage data={bootstrap} />;
    case "ippool-public":
      return <IpPoolPublicPage data={bootstrap} />;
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

export const App: React.FC<AppProps> = ({ bootstrap }) => (
  <AppErrorBoundary>{renderPage(bootstrap)}</AppErrorBoundary>
);

export default App;
