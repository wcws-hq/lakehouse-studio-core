// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { KeyRound } from "lucide-react";
import { Section } from "@/components/admin/SettingsShell";
import { TokenManager } from "@/components/admin/tokens/TokenManager";
import type { Principal } from "@/components/admin/types";
import { useFetch } from "@/components/admin/ui";
import type { AccountPrincipal } from "./IdentityTypes";

/** Tokens of one service principal, managed with the same scoped token UI as the workspace settings. */
export default function IdentityTokens({ principal }: { principal: AccountPrincipal }) {
  const me = useFetch<Principal>("/api/settings/whoami");
  const path = `/api/account/service-principals/${principal.id}/tokens`;
  return (
    <Section title="Access tokens" icon={<KeyRound />} hue="amber" bare>
      <TokenManager listPath={path} basePath={path} me={me.data} owners={[principal]}
        createBlocked={principal.active ? undefined : "This service principal is inactive."}
        intro={<span className="text-[13px] text-[var(--muted)]">A token authenticates API requests as this service principal.</span>} />
    </Section>
  );
}
