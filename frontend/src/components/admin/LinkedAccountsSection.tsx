// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Link2 } from "lucide-react";
import { Suspense, useEffect, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { API, api } from "@/app/lib";
import { Button, buttonClass } from "@/components/shell/Button";
import { useAuth } from "@/components/auth/session";
import { toast } from "@/components/shell/toast";
import { ConfirmPasswordDialog } from "./ConfirmPasswordDialog";
import { Section, SectionSkeleton, SettingRow } from "./SettingsShell";
import { ErrorBanner, useFetch } from "./ui";

type LinkedItem = { issuer: string; subject: string; email: string | null; linked_at: number };
type Linked = { available: boolean; provider: string; items: LinkedItem[] };

/** Reports the outcome of a link attempt from the query string the server redirected back with, then removes it from the URL. */
function LinkResult() {
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const [result] = useState(() => ({ linked: params.get("linked"), error: params.get("link_error") }));
  const present = params.has("linked") || params.has("link_error");

  useEffect(() => {
    if (!present) return;
    if (result.error) toast.error(result.error, { id: "link-result" });
    else if (result.linked) toast.success("Account linked. You can now sign in with it.", { id: "link-result" });
    router.replace(pathname);
  }, [present, result, pathname, router]);

  return null;
}

function LinkedAccounts() {
  const { status } = useAuth();
  const linked = useFetch<Linked>("/api/auth/linked");
  const [target, setTarget] = useState<LinkedItem | null>(null);
  const needsPassword = !!status.user?.has_password;
  const data = linked.data;

  return (
    <>
      {linked.error && <ErrorBanner>{linked.error}</ErrorBanner>}
      {data && (
        <>
          {data.items.length === 0 && (
            <SettingRow title="No linked accounts" icon={<Link2 />} hue="cyan" description={data.available ? `Link your ${data.provider} account to sign in with it.` : "No single sign-on provider is configured for this workspace."} />
          )}
          {data.items.map((item) => (
            <SettingRow key={`${item.issuer}|${item.subject}`} title={item.email ?? item.subject} icon={<Link2 />} hue="cyan"
              description={`${data.provider}. Linked ${new Date(item.linked_at * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" })}.`}>
              <Button variant="danger" aria-label={`Unlink ${item.email ?? item.subject}`} onClick={() => setTarget(item)}>Unlink</Button>
            </SettingRow>
          ))}
          {data.available && (
            <div className="border-t border-[var(--divider)] py-4">
              <a href={`${API}/api/auth/linked/start`} className={buttonClass("default")}>Link {data.provider}</a>
            </div>
          )}
        </>
      )}
      {!data && !linked.error && <SectionSkeleton rows={1} inside />}
      {target && (
        <ConfirmPasswordDialog title="Unlink account" confirmLabel="Unlink" danger askPassword={needsPassword} onClose={() => setTarget(null)}
          description={`You will no longer be able to sign in with ${target.email ?? target.subject}.`}
          onSubmit={async (password) => {
            await api<{ ok: boolean }>("/api/auth/linked", {
              method: "DELETE",
              body: JSON.stringify({ issuer: target.issuer, subject: target.subject, ...(needsPassword ? { password } : {}) }),
            });
            toast.success("Account unlinked");
            linked.reload();
            setTarget(null);
          }} />
      )}
    </>
  );
}

/** Identity-provider accounts that can sign in as this user. */
export default function LinkedAccountsSection() {
  return (
    <Section title="Linked accounts" icon={<Link2 />} hue="cyan" description="Single sign-on accounts that can sign in as you.">
      <Suspense fallback={null}><LinkResult /></Suspense>
      <LinkedAccounts />
    </Section>
  );
}
