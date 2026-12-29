// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Mail, ShieldCheck, User } from "lucide-react";
import { api } from "@/app/lib";
import { AuthAlert } from "@/components/auth/AuthAlert";
import { PasswordField, type PasswordCheck } from "@/components/auth/PasswordField";
import { useAuth } from "@/components/auth/session";
import { Button, Field, Input, toast } from "@/components/shell";
import { AUTH_BUTTON } from "@/components/auth/authStyles";
import { emailProblem } from "@/components/auth/email";
import { CONTROL } from "./ui";

/** Step 1: the owner enters their own name, email and password. The server creates the account and the session when this succeeds. */
export default function OwnerStep({ onCreated }: { onCreated: () => void }) {
  const { status, refresh } = useAuth();
  const codeRequired = !!status.setup_code_required;
  const minLength = status.password_policy?.min_length ?? 12;
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [email, setEmail] = useState(status.setup_user ?? "");
  const [emailSeen, setEmailSeen] = useState(false);
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const [check, setCheck] = useState<PasswordCheck | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const problem = emailProblem(email);
  const mismatch = again !== "" && again !== password;
  const invalid = !name.trim() || problem !== null || password.length < minLength || password !== again || check?.ok === false || (codeRequired && !code.trim());

  async function submit() {
    if (busy || invalid) return;
    setBusy(true);
    setError(null);
    try {
      await api("/api/auth/setup", {
        method: "POST", quiet: true,
        body: JSON.stringify({ email: email.trim().toLowerCase(), display_name: name.trim(), password, setup_code: code.trim() || null }),
      });
      await refresh();
      toast.success("Owner account created");
      onCreated();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  return (
    <form className="flex flex-col gap-4" noValidate onSubmit={(e) => { e.preventDefault(); void submit(); }}>
      {error && <AuthAlert>{error}</AuthAlert>}
      {codeRequired && (
        <Field label="Setup code">
          <Input autoFocus name="setup-code" autoComplete="off" spellCheck={false} value={code} onChange={(e) => setCode(e.target.value)}
            leading={<ShieldCheck />} wrapperClassName={CONTROL} />
        </Field>
      )}
      <Field label="Full name">
        <Input autoFocus={!codeRequired} name="name" autoComplete="name" value={name} maxLength={100} onChange={(e) => setName(e.target.value)}
          leading={<User />} wrapperClassName={CONTROL} />
      </Field>
      <Field label="Owner email" error={emailSeen && problem ? problem : undefined} hint={emailSeen && problem ? undefined : "This is the address you sign in with. You can change it later in your profile."}>
        <Input type="email" name="username" autoComplete="username" spellCheck={false} placeholder="you@example.com" value={email} invalid={emailSeen && problem !== null}
          onChange={(e) => setEmail(e.target.value)} onBlur={() => setEmailSeen(true)} leading={<Mail />} wrapperClassName={CONTROL} />
      </Field>
      <PasswordField name="new-password" label="Password" value={password} onChange={setPassword} autoComplete="new-password" email={email.trim().toLowerCase()} meter onCheck={setCheck}
        hint={`At least ${minLength} characters.`} />
      <PasswordField name="confirm-password" label="Repeat password" value={again} onChange={setAgain} autoComplete="new-password"
        error={mismatch ? "Passwords do not match" : undefined} />
      <Button type="submit" variant="primary" loading={busy} disabled={invalid} className={AUTH_BUTTON}>{busy ? "Creating account" : "Create owner account"}</Button>
    </form>
  );
}
