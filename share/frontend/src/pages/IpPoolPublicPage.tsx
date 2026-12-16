import React from "react";
import { AppShell } from "../layout/AppShell";
import { PublicShell } from "../layout/PublicShell";
import { PoolShowcaseBoard } from "../components/showcase/PoolShowcaseBoard";
import type { IpPoolPublicBootstrap } from "../types/ippool";

export interface IpPoolPublicPageProps {
  data: IpPoolPublicBootstrap;
}

export const IpPoolPublicPage: React.FC<IpPoolPublicPageProps> = ({ data }) => {
  if (data.role === "anon") {
    return (
      <PublicShell role="anon" activeHref="/ippool">
        <PoolShowcaseBoard initialShowcase={data.showcase} role="anon" />
      </PublicShell>
    );
  }

  return (
    <AppShell role={data.role} active="ippool" logoutCsrf={data.logoutCsrf}>
      <PoolShowcaseBoard initialShowcase={data.showcase} role={data.role} />
    </AppShell>
  );
};

export default IpPoolPublicPage;
