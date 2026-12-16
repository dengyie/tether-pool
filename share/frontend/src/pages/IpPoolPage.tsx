import React, { useEffect, useRef, useState } from "react";
import { PoolConsoleShell, type IpPoolSectionId } from "../layout/PoolConsoleShell";
import { IpPoolOpsWorkspace } from "../components/ippool/IpPoolOpsWorkspace";
import type { IpPoolBootstrap, PoolAdminOverview } from "../types/ippool";

export interface IpPoolPageProps {
  data: IpPoolBootstrap;
}

const VALID_SECTIONS: ReadonlySet<IpPoolSectionId> = new Set([
  "overview",
  "subscriptions",
  "automation",
  "share",
  "diagnostics",
]);

function readSectionFromHash(): IpPoolSectionId {
  if (typeof window === "undefined" || !window.location) return "overview";
  const raw = (window.location.hash || "").replace(/^#/, "").trim() as IpPoolSectionId;
  return VALID_SECTIONS.has(raw) ? raw : "overview";
}

export const IpPoolPage: React.FC<IpPoolPageProps> = ({ data }) => {
  const [section, setSection] = useState<IpPoolSectionId>(() => readSectionFromHash());
  const [overview, setOverview] = useState<PoolAdminOverview>(data.overview);
  const isFirstRenderRef = useRef(true);

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") {
      return;
    }
    const onHashChange = () => {
      const next = readSectionFromHash();
      setSection((prev) => (prev === next ? prev : next));
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  useEffect(() => {
    if (isFirstRenderRef.current) {
      isFirstRenderRef.current = false;
      return;
    }
    if (
      typeof window !== "undefined" &&
      window.history &&
      typeof window.history.replaceState === "function"
    ) {
      try {
        if (window.location?.hash !== `#${section}`) {
          window.history.replaceState(null, "", `#${section}`);
        }
      } catch {
        // ignore restricted history environments
      }
    }
  }, [section]);

  const subWarningCount = overview.subscriptions?.summary.warning_sources || 0;
  const runningJobFlag = Boolean(overview.jobs?.running);

  return (
    <PoolConsoleShell
      activeSection={section}
      onSectionChange={setSection}
      warningCount={subWarningCount}
      runningJob={runningJobFlag}
      logoutCsrf={data.logoutCsrf}
      actor={data.actor}
    >
      <IpPoolOpsWorkspace
        csrf={data.csrf}
        overview={overview}
        section={section}
        onSectionChange={setSection}
        onOverviewChange={setOverview}
      />
    </PoolConsoleShell>
  );
};

export default IpPoolPage;
