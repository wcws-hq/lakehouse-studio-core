// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { SsoSummary } from "@/components/account/SettingsTypes";

export type StepId = "owner" | "organization" | "signin" | "mfa" | "sso" | "email" | "summary";
export type StepState = "done" | "skipped";

export type StepMeta = { id: StepId; label: string; title: string; description: string; optional: boolean };

export const STEPS: StepMeta[] = [
  { id: "owner", label: "Owner", title: "Create the owner account", description: "Enter your own name and email. You sign in with that email, and as the owner you have full control of the account.", optional: false },
  { id: "organization", label: "Organization", title: "Name and brand your account", description: "People see this on the sign-in page and in invitations. You can change it later.", optional: true },
  { id: "signin", label: "Sign-in methods", title: "Choose how people sign in", description: "Set the sign-in methods and the password rules for everyone in the account.", optional: true },
  { id: "mfa", label: "Your two-step verification", title: "Protect your own account", description: "Add an authenticator app or a passkey, and keep your recovery codes somewhere safe.", optional: true },
  { id: "sso", label: "Single sign-on", title: "Connect single sign-on", description: "Let people sign in with your company identity provider.", optional: true },
  { id: "email", label: "Email", title: "Set up outgoing email", description: "Lets Lakehouse Studio send invitations, password reset links and sign-in notices.", optional: true },
  { id: "summary", label: "Summary", title: "Review and finish", description: "Everything you set up is saved. You can change all of it later in the account console.", optional: false },
];

export function stepIndex(id: StepId): number {
  return STEPS.findIndex((s) => s.id === id);
}

/** What the wizard remembers in this browser so a reload resumes where it stopped. Nothing secret is ever stored. */
export type WizardRecord = { step: StepId; status: Partial<Record<StepId, StepState>> };

export type SettingsValues = {
  account_name: string;
  brand_product_name: string;
  brand_accent: string;
  brand_welcome: string;
  brand_terms_url: string;
  brand_privacy_url: string;
  brand_support_contact: string;
  password_min_length: number;
  password_require_complexity: boolean;
  password_history: number;
  password_breach_check: boolean;
  passkey_login: boolean;
  password_login: boolean;
  trusted_device_days: number;
  mfa_required: boolean;
};

export type LogoState = { set: boolean; url: string | null; bytes: number };

export type SettingsView = { settings: SettingsValues; logo: LogoState; sso: SsoSummary };

export type MailServer = { configured: boolean; masked: string | null };

export type MfaSummary = { enabled: boolean; totp: boolean; passkeys: { id: string }[]; recovery_remaining: number };

/** What the wizard hands every step: where to go next, and how to change a setting on the server. */
export type StepCtx = {
  /** Undefined on the first step the wizard can show a Back button for. */
  back?: () => void;
  /** Marks the current step and moves to the next one. */
  complete: (state: StepState) => void;
  goTo: (id: StepId) => void;
  saveSettings: (patch: Partial<SettingsValues>) => Promise<void>;
  reloadSettings: () => Promise<void>;
  /** Re-reads the sign-in status so the page header picks up new branding. */
  refreshBranding: () => Promise<void>;
};
