// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { api } from "@/app/lib";
import { Button } from "@/components/shell/Button";
import { Dialog } from "@/components/shell/Dialog";
import { toast } from "@/components/shell/toast";
import { PasswordField, type PasswordCheck } from "./PasswordField";
import { useAuth } from "./session";

/** Change your own password: the current one, a new one with the server's strength meter, and a repeat. Policy errors stay in the dialog. */
export function ChangePasswordDialog({ onClose }: { onClose: () => void }) {
  const { status } = useAuth();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [check, setCheck] = useState<PasswordCheck | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const mismatch = again !== "" && next !== again;
  const valid = !!current && !!next && next === again && check?.ok !== false;

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      await api("/api/auth/password", { method: "PUT", quiet: true, body: JSON.stringify({ current_password: current, new_password: next }) });
      toast.success("Password changed. Your other sessions were signed out.");
      onClose();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }

  return (
    <Dialog title="Change password" onClose={onClose} dismissOnBackdrop={!busy} footer={<>
      <Button onClick={onClose} disabled={busy}>Cancel</Button>
      <Button variant="primary" loading={busy} disabled={!valid} onClick={() => void submit()}>Change password</Button>
    </>}>
      <form className="flex flex-col gap-4" onSubmit={(e) => { e.preventDefault(); if (!busy && valid) void submit(); }}>
        <PasswordField name="current-password" label="Current password" value={current} onChange={setCurrent} autoComplete="current-password" autoFocus />
        <PasswordField name="new-password" label="New password" value={next} onChange={setNext} autoComplete="new-password" email={status.user?.username} meter onCheck={setCheck} />
        <PasswordField name="repeat-password" label="Repeat new password" value={again} onChange={setAgain} autoComplete="new-password" error={mismatch ? "Passwords do not match" : undefined} />
        {error && <div role="alert" className="rounded border border-[var(--err)] bg-[var(--err-bg)] px-3 py-2 text-[var(--err)]">{error}</div>}
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}
