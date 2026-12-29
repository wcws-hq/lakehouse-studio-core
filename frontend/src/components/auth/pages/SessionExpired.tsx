// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useSearchParams } from "next/navigation";
import { Clock3 } from "lucide-react";
import { Button } from "@/components/shell/Button";
import AuthShell from "../AuthShell";
import { AUTH_BUTTON } from "../authStyles";
import { safeNext } from "../next";
import { StateMark } from "../StateMark";

/** For links that arrive here from outside the app when a session timed out. Signing in returns to `?next=`. */
export default function SessionExpired() {
  const next = safeNext(useSearchParams().get("next"));
  return (
    <AuthShell title="Your session has expired" subtitle="For your security you were signed out. Sign in again to pick up where you left off.">
      <div className="flex flex-col items-start gap-5">
        <StateMark tone="warn" icon={<Clock3 size={22} />} />
        <Button variant="primary" href={next === "/" ? "/login" : `/login?next=${encodeURIComponent(next)}`} className={AUTH_BUTTON}>Sign in</Button>
      </div>
    </AuthShell>
  );
}
