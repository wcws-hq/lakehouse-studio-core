// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useSearchParams } from "next/navigation";
import { Button } from "@/components/shell/Button";
import { AuthAlert } from "../AuthAlert";
import AuthShell from "../AuthShell";
import { AUTH_BUTTON, AUTH_BUTTON_QUIET } from "../authStyles";
import { useAuth } from "../session";
import { useBranding } from "../useBranding";

const REASONS: Record<string, string> = {
  idle: "You were signed out because you were inactive for a while.",
  revoked: "Your session was ended from another device or by an administrator.",
  expired: "Your session expired.",
};

/** Where the browser lands after signing out (and after an identity provider finished its sign out). */
export default function LoggedOut() {
  const { status } = useAuth();
  const { product_name } = useBranding();
  const reason = REASONS[useSearchParams().get("reason") ?? ""];
  return (
    <AuthShell title="You have been signed out" subtitle={reason ?? "Your session has ended on this browser."}>
      <div className="flex flex-col items-start gap-5">
        {status.authenticated && <AuthAlert tone="info">You are signed in again{status.user ? ` as ${status.user.username}` : ""} in this browser.</AuthAlert>}
        <div className="flex w-full flex-col gap-2.5">
          {status.authenticated
            ? <Button variant="primary" href="/" className={AUTH_BUTTON}>Open {product_name}</Button>
            : <Button variant="primary" href="/login" className={AUTH_BUTTON}>Sign in again</Button>}
          {status.authenticated && <Button href="/login" className={AUTH_BUTTON_QUIET}>Sign in as someone else</Button>}
        </div>
      </div>
    </AuthShell>
  );
}
