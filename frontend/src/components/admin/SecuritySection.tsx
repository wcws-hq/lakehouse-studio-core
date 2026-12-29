// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { FingerprintPattern, LifeBuoy, MonitorSmartphone, ShieldCheck, Smartphone } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Badge } from "@/components/shell/Badge";
import { Button } from "@/components/shell/Button";
import { toast } from "@/components/shell/toast";
import { Dialog } from "@/components/shell/Dialog";
import { Field, Input } from "@/components/shell/Input";
import { ConfirmPasswordDialog } from "./ConfirmPasswordDialog";
import { RecoveryCodesDialog } from "./RecoveryCodesDialog";
import { PASSKEYS_UNSUPPORTED, createPasskey, passkeyError, passkeysSupported } from "./passkeys";
import { LinkBtn, Section, SectionSkeleton, SettingRow } from "./SettingsShell";
import { ErrorBanner, useFetch } from "./ui";

type Passkey = { id: string; name: string; created_at: number; last_used_at: number | null };
type MfaSummary = { enabled: boolean; totp: boolean; totp_pending: boolean; passkeys: Passkey[]; recovery_remaining: number };
type WithCodes = MfaSummary & { recovery_codes: string[] | null };
type Enrollment = { secret: string; uri: string; qr_svg: string };

type DialogState =
  | { kind: "totp-password" }
  | { kind: "totp-code"; enrollment: Enrollment }
  | { kind: "totp-remove" }
  | { kind: "passkey-add" }
  | { kind: "passkey-remove"; passkey: Passkey }
  | { kind: "recovery-regenerate" }
  | { kind: "recovery-codes"; codes: string[] };

const json = (body: unknown) => JSON.stringify(body);
const day = (unix: number) => new Date(unix * 1000).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });

function TotpCodeDialog({ enrollment, onDone, onClose }: { enrollment: Enrollment; onDone: (codes: string[] | null) => void; onClose: () => void }) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const valid = /^\d{6}$/.test(code);

  async function submit() {
    if (busy || !valid) return;
    setBusy(true);
    try {
      const res = await api<WithCodes>("/api/auth/mfa/totp/confirm", { method: "POST", body: json({ code }) });
      toast.success("Authenticator app turned on");
      onDone(res.recovery_codes);
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Dialog title="Set up an authenticator app" dismissOnBackdrop={false} onClose={() => { if (!busy) onClose(); }}
      description="Scan the QR code with an authenticator app, then enter the 6-digit code it shows."
      footer={<>
        <Button disabled={busy} onClick={onClose}>Cancel</Button>
        <Button variant="primary" loading={busy} disabled={!valid} onClick={submit}>Verify and turn on</Button>
      </>}>
      <form className="flex flex-col gap-3" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        {/* eslint-disable-next-line @next/next/no-img-element -- an inline SVG data URL, nothing for next/image to optimize */}
        <img alt="QR code for the authenticator app" width={192} height={192} className="self-center rounded bg-white p-2"
          src={`data:image/svg+xml;utf8,${encodeURIComponent(enrollment.qr_svg)}`} />
        <div>
          <div className="text-[12px] text-[var(--muted)]">Cannot scan it? Enter this key manually</div>
          <code className="mono block break-all select-all">{enrollment.secret}</code>
        </div>
        <Field label="Authentication code">
          <Input autoFocus inputMode="numeric" autoComplete="one-time-code" placeholder="123456" value={code}
            onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))} wrapperClassName="w-full" />
        </Field>
        <button type="submit" hidden />
      </form>
    </Dialog>
  );
}

function AddPasskeyDialog({ onDone, onClose }: { onDone: (codes: string[] | null) => void; onClose: () => void }) {
  const [name, setName] = useState("");
  return (
    <ConfirmPasswordDialog title="Add a passkey" confirmLabel="Continue" canSubmit={name.trim() !== ""} onClose={onClose}
      description="Enter your password, then follow your browser's prompt to create the passkey on this device or a security key."
      onSubmit={async (password) => {
        if (!passkeysSupported()) throw new Error(PASSKEYS_UNSUPPORTED);
        const { options, token } = await api<{ options: unknown; token: string }>("/api/auth/mfa/passkeys/options", { method: "POST", body: json({ password }) });
        let credential: unknown;
        try { credential = await createPasskey(options); } catch (e) { throw new Error(passkeyError(e)); }
        const res = await api<WithCodes>("/api/auth/mfa/passkeys", { method: "POST", body: json({ token, credential, name: name.trim() }) });
        toast.success("Passkey added");
        onDone(res.recovery_codes);
      }}>
      <Field label="Passkey name" hint="Helps you tell your passkeys apart, for example Work laptop.">
        <Input autoFocus maxLength={64} value={name} onChange={(e) => setName(e.target.value)} wrapperClassName="w-full" />
      </Field>
    </ConfirmPasswordDialog>
  );
}

/** Two-step verification for the signed-in user: authenticator app, passkeys and recovery codes. */
export default function SecuritySection() {
  const mfa = useFetch<MfaSummary>("/api/auth/mfa");
  const [dialog, setDialog] = useState<DialogState | null>(null);
  const m = mfa.data;
  const close = () => setDialog(null);
  const finish = (codes: string[] | null) => {
    mfa.reload();
    setDialog(codes ? { kind: "recovery-codes", codes } : null);
  };
  const changed = async (path: string, init: RequestInit, message: string) => {
    await api<MfaSummary>(path, init);
    toast.success(message);
    mfa.reload();
    close();
  };

  return (
    <Section title="Security" icon={<ShieldCheck />} hue="rose" description="Two-step verification for your own sign-in.">
      {mfa.error && <ErrorBanner>{mfa.error}</ErrorBanner>}
      {m && (
        <>
          <SettingRow title="Two-step verification" icon={<ShieldCheck />} hue="rose" description="Ask for a second proof, such as a code from an authenticator app or a passkey, after your password when you sign in.">
            <Badge tone={m.enabled ? "ok" : "neutral"} dot>{m.enabled ? "On" : "Off"}</Badge>
          </SettingRow>
          <SettingRow title="Authenticator app" icon={<Smartphone />} hue="blue"
            description={m.totp ? "An authenticator app is set up. Sign-in asks for its 6-digit code."
              : m.totp_pending ? "Setup was started but not finished. Set up again to get a new code."
              : "Use an app such as 1Password, Authy or Google Authenticator to generate sign-in codes."}>
            {m.totp
              ? <Button variant="danger" onClick={() => setDialog({ kind: "totp-remove" })}>Remove</Button>
              : <Button onClick={() => setDialog({ kind: "totp-password" })}>Set up</Button>}
          </SettingRow>
          <SettingRow title="Passkeys" icon={<FingerprintPattern />} hue="violet"
            description={passkeysSupported() ? "Sign in with your fingerprint, face, screen lock or a security key." : PASSKEYS_UNSUPPORTED}>
            <Button disabled={!passkeysSupported()} onClick={() => setDialog({ kind: "passkey-add" })}>Add passkey</Button>
          </SettingRow>
          {m.passkeys.map((p) => (
            <SettingRow key={p.id} title={p.name} icon={<FingerprintPattern />} hue="violet" description={`Added ${day(p.created_at)}. ${p.last_used_at ? `Last used ${day(p.last_used_at)}.` : "Never used."}`}>
              <Button variant="danger" aria-label={`Remove passkey ${p.name}`} onClick={() => setDialog({ kind: "passkey-remove", passkey: p })}>Remove</Button>
            </SettingRow>
          ))}
          <SettingRow title="Recovery codes" icon={<LifeBuoy />} hue="amber"
            description={m.enabled ? `${m.recovery_remaining} unused ${m.recovery_remaining === 1 ? "code" : "codes"} left. Each code signs you in once if you lose your authenticator or passkey.`
              : "Created when you turn on two-step verification."}>
            {m.enabled && <Button onClick={() => setDialog({ kind: "recovery-regenerate" })}>Regenerate</Button>}
          </SettingRow>
        </>
      )}
      <SettingRow title="Sessions and trusted devices" icon={<MonitorSmartphone />} hue="violet" description="See where you are signed in, sign out devices you do not recognise and revoke trusted devices.">
        <LinkBtn href="/settings/user/sessions">Manage sessions</LinkBtn>
      </SettingRow>
      {!m && !mfa.error && <SectionSkeleton rows={4} inside />}

      {dialog?.kind === "totp-password" && (
        <ConfirmPasswordDialog title="Set up an authenticator app" confirmLabel="Continue" onClose={close}
          description="Enter your password to start. Next you will scan a QR code."
          onSubmit={async (password) => {
            const enrollment = await api<Enrollment>("/api/auth/mfa/totp", { method: "POST", body: json({ password }) });
            setDialog({ kind: "totp-code", enrollment });
          }} />
      )}
      {dialog?.kind === "totp-code" && <TotpCodeDialog enrollment={dialog.enrollment} onDone={finish} onClose={close} />}
      {dialog?.kind === "totp-remove" && (
        <ConfirmPasswordDialog title="Remove authenticator app" confirmLabel="Remove" danger onClose={close}
          description="Codes from your authenticator app will no longer work to sign in."
          onSubmit={(password) => changed("/api/auth/mfa/totp", { method: "DELETE", body: json({ password }) }, "Authenticator app removed")} />
      )}
      {dialog?.kind === "passkey-add" && <AddPasskeyDialog onDone={finish} onClose={close} />}
      {dialog?.kind === "passkey-remove" && (
        <ConfirmPasswordDialog title="Remove passkey" confirmLabel="Remove" danger onClose={close}
          description={`The passkey "${dialog.passkey.name}" will no longer work to sign in.`}
          onSubmit={(password) => changed(`/api/auth/mfa/passkeys/${encodeURIComponent(dialog.passkey.id)}`, { method: "DELETE", body: json({ password }) }, "Passkey removed")} />
      )}
      {dialog?.kind === "recovery-regenerate" && (
        <ConfirmPasswordDialog title="Regenerate recovery codes" confirmLabel="Regenerate" onClose={close}
          description="Your current recovery codes stop working as soon as new ones are created."
          onSubmit={async (password) => {
            const res = await api<{ recovery_codes: string[] }>("/api/auth/mfa/recovery-codes", { method: "POST", body: json({ password }) });
            toast.success("Recovery codes regenerated");
            finish(res.recovery_codes);
          }} />
      )}
      {dialog?.kind === "recovery-codes" && <RecoveryCodesDialog codes={dialog.codes} onClose={close} />}
    </Section>
  );
}
