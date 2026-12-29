// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Mail } from "lucide-react";
import { api } from "@/app/lib";
import { Button } from "@/components/shell/Button";
import { Dialog } from "@/components/shell/Dialog";
import { Field, Input } from "@/components/shell/Input";
import { toast } from "@/components/shell/toast";
import { AuthAlert } from "./AuthAlert";
import { emailProblem } from "./email";
import { PasswordField } from "./PasswordField";
import { useAuth } from "./session";

type Answer = { status: "changed" } | { status: "confirmation_sent"; email: string };

/**
 * Change the email you sign in with. With a mail server the new address gets a confirmation link and the change happens when it is opened; without one
 * the change is made at once. An account with a password always asks for it, so a borrowed browser session cannot move the account to another mailbox.
 */
export function ChangeEmailDialog({ onClose, onChanged }: { onClose: () => void; onChanged: () => void }) {
  const { status, refresh } = useAuth();
  const user = status.user;
  const byMail = status.password_reset;
  const [email, setEmail] = useState("");
  const [seen, setSeen] = useState(false);
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [sentTo, setSentTo] = useState<string | null>(null);

  const problem = emailProblem(email);
  const same = email.trim().toLowerCase() === user?.username.toLowerCase();
  const valid = problem === null && !same && (!user?.has_password || password !== "");

  async function submit() {
    if (busy || !valid) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api<Answer>("/api/auth/email/change", {
        method: "POST", quiet: true,
        body: JSON.stringify({ email: email.trim().toLowerCase(), current_password: user?.has_password ? password : null }),
      });
      if (r.status === "confirmation_sent") { setSentTo(r.email); setBusy(false); return; }
      await refresh();
      onChanged();
      toast.success("Your email was changed. Your other sessions were signed out.");
      onClose();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  if (sentTo) {
    return (
      <Dialog title="Check your email" onClose={onClose} footer={<Button variant="primary" onClick={onClose}>Done</Button>}>
        <p className="text-[var(--muted)]">We sent a confirmation link to <span className="font-medium text-[var(--text)]">{sentTo}</span>. Open it in this browser while you are signed in. Your email changes when you do, and the link works once.</p>
      </Dialog>
    );
  }

  return (
    <Dialog title="Change email" onClose={onClose} dismissOnBackdrop={!busy} footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!valid} onClick={() => void submit()}>{byMail ? "Send confirmation email" : "Change email"}</Button>
    </>}>
      <form className="flex flex-col gap-4" noValidate onSubmit={(e) => { e.preventDefault(); void submit(); }}>
        <p className="text-[var(--muted)]">
          {byMail ? "We send a link to the new address. Your email changes when you open it." : "Your email changes right away and your other sessions are signed out."} You sign in with the new address afterwards.
        </p>
        {error && <AuthAlert>{error}</AuthAlert>}
        <Field label="New email" error={seen && problem ? problem : same ? "That is already your email" : undefined}>
          <Input type="email" name="new-email" autoComplete="email" spellCheck={false} autoFocus placeholder="you@example.com" value={email} leading={<Mail />}
            invalid={(seen && problem !== null) || same} onChange={(e) => setEmail(e.target.value)} onBlur={() => setSeen(true)} />
        </Field>
        {user?.has_password && (
          <PasswordField name="current-password" label="Current password" value={password} onChange={setPassword} autoComplete="current-password" />
        )}
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}
