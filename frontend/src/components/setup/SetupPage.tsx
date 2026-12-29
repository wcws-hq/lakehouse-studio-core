// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect } from "react";
import { useRouter } from "next/navigation";
import AuthShell from "@/components/auth/AuthShell";
import { useAuth } from "@/components/auth/session";
import { Spinner } from "@/components/shell";
import SetupWizard from "./SetupWizard";

/**
 * Who may see the wizard: nobody until the owner exists, then only the signed-in owner while the wizard is pending.
 * Anyone else (setup finished, or not the owner) is sent on, so the wizard cannot be reopened.
 */
export default function SetupPage() {
  const { status } = useAuth();
  const router = useRouter();
  const open = status.setup_required || (status.authenticated && status.setup_wizard_pending);

  useEffect(() => {
    if (!open) router.replace(status.authenticated ? "/" : "/login");
  }, [open, status.authenticated, router]);

  if (open) return <SetupWizard />;
  return (
    <AuthShell size="sm" title="Opening Lakehouse Studio">
      <div className="flex min-h-24 items-center justify-center"><Spinner size={20} label="Redirecting" /></div>
    </AuthShell>
  );
}
