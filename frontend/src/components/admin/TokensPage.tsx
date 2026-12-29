// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Page } from "./SettingsShell";
import { TokenManager } from "./tokens/TokenManager";
import AuthorizedApps from "./tokens/AuthorizedApps";
import type { Principal } from "./types";
import { Check, ErrorBanner, useFetch } from "./ui";

export default function TokensPage() {
  const [all, setAll] = useState(false);
  const me = useFetch<Principal>("/api/settings/whoami");
  const person = me.data;
  const isAdmin = person?.permissions?.includes("admin.manage") ?? false;
  const users = useFetch<Principal[]>(isAdmin ? "/api/settings/users" : null);
  const sps = useFetch<Principal[]>(isAdmin ? "/api/settings/service-principals" : null);
  const error = me.error ?? users.error ?? sps.error;
  const ready = person !== null && (!isAdmin || (users.data !== null && sps.data !== null));
  const owners = isAdmin ? [...(users.data ?? []), ...(sps.data ?? [])].filter((p) => p.active) : person ? [person] : [];

  return (
    <Page trail={[{ label: "User settings" }, { label: "Developer", href: "/settings/user/developer" }]} title="Access tokens">
      {error && <ErrorBanner>{error}</ErrorBanner>}
      <p className="mt-3 text-[13px]">
        Personal access tokens authenticate scripts and pipelines to the Lakehouse Studio API. Each token is limited to the permissions you choose and never does more than its owner can.
      </p>
      <TokenManager listPath={`/api/settings/tokens${all ? "?all=true" : ""}`} basePath="/api/settings/tokens" me={ready ? person : null} owners={owners} showOwner={all}
        toolbar={isAdmin && <Check checked={all} onChange={setAll}>Show tokens of all users and service principals</Check>} />
      <AuthorizedApps />
    </Page>
  );
}
