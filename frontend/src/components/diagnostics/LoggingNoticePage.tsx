// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { Button } from "@/components/shell/Button";
import AuthShell from "@/components/auth/AuthShell";
import { AUTH_BUTTON, AUTH_BUTTON_QUIET } from "@/components/auth/authStyles";
import { useAuth } from "@/components/auth/session";

const LOGGED = [
  "Request metadata: which page or API route was called, the method, the result, how long it took, and a request ID.",
  "Page views: which pages you open and when.",
  "Errors: the error message, where in the code it happened, and the last 50 steps before it (page changes, clicks on buttons and links by their label, API calls).",
  "Your IP address, stored as a keyed hash so it can be compared but not read back.",
  "Who you are (your user) and the time of each entry.",
];

const NEVER_LOGGED = [
  "Passwords, and anything you type into a form.",
  "Query results and the data in your tables.",
  "SQL text and notebook code.",
  "AI prompts and answers.",
  "Request and response bodies.",
  "Cookies and access tokens.",
];

function Block({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mt-6 first:mt-0">
      <h2 className="text-[14px] font-semibold leading-6">{title}</h2>
      <div className="mt-1.5 text-[var(--muted)]">{children}</div>
    </section>
  );
}

function List({ items }: { items: string[] }) {
  return <ul className="list-disc space-y-1.5 pl-5 marker:text-[var(--faint)]">{items.map((i) => <li key={i}>{i}</li>)}</ul>;
}

/** The public page that says plainly what Lakehouse Studio records about activity and errors, what it never records, who can see it, and for how long. */
export default function LoggingNoticePage() {
  const { status } = useAuth();
  return (
    <AuthShell size="lg" title="What is logged"
      subtitle="Activity and errors are logged to help support and security. No passwords or data contents are recorded.">
      <div className="text-[13px] leading-6">
        <Block title="What is logged"><List items={LOGGED} /></Block>
        <Block title="What is never logged"><List items={NEVER_LOGGED} /></Block>
        <Block title="Who can see it">
          People who hold the diagnostics permissions, and workspace administrators. Every time someone opens a person&apos;s activity trail, that is recorded too.
        </Block>
        <Block title="How long it is kept">
          Your workspace administrator sets the retention. Unless changed, activity is kept for 30 days and errors for 90 days. After that it is deleted.
        </Block>
        <Block title="Your choices">
          If your workspace allows it, you can opt out in Settings, Privacy. You can also download the diagnostics data held about you from the same page.
          An administrator can switch on a fuller activity trail for one account for a limited number of days to investigate a problem; the Privacy page says when that is the case.
        </Block>
      </div>
      <div className="mt-7">
        {status.authenticated
          ? <Button variant="primary" href="/settings/user/privacy" className={AUTH_BUTTON}>Open privacy settings</Button>
          : <Button href="/login" className={AUTH_BUTTON_QUIET}>Back to sign in</Button>}
      </div>
    </AuthShell>
  );
}
