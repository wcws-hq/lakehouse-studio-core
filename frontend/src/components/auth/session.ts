// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext, useContext } from "react";
import { API } from "@/app/lib";

export type SessionUser = {
  id: string; username: string; display_name: string; roles: string[]; groups: string[]; permissions: string[]; has_password: boolean; mfa_enabled: boolean;
  /** The account requires a second factor and this user has none yet: the gate shows the enrolment notice instead of the app. */
  mfa_enrollment_required: boolean;
  /** An administrator asked this user to choose a new password: the gate shows the forced change screen until PUT /api/auth/password succeeds. */
  password_change_required: boolean;
  is_account_admin: boolean;
};

/** Sign-in page branding set by the account admin (account settings). `product_name` is never empty. */
export type Branding = {
  product_name: string;
  org_name: string;
  /** "#rrggbb" or null for the built-in colors. */
  accent: string | null;
  welcome: string;
  terms_url: string;
  privacy_url: string;
  support_contact: string;
  /** Path on the API ("/api/auth/branding/logo?v=abc") or null for the built-in mark. */
  logo_url: string | null;
};

export type AuthStatus = {
  mode: "enabled" | "disabled";
  setup_required: boolean;
  setup_user?: string | null;
  setup_code_required?: boolean;
  authenticated: boolean;
  user: SessionUser | null;
  sso: { enabled: boolean; name: string };
  saml: { id: string; name: string; provider: string }[];
  branding: Branding;
  version: string;
  /** False when the server runs with LAKEHOUSE_PUBLIC_SITE=off: there is no public landing page or request-access form to send visitors to. */
  public_site: boolean;
  /** Sign-in methods the account allows. */
  methods: { password: boolean; passkey: boolean };
  /** A mail server exists, so a reset email can be sent. */
  password_reset: boolean;
  password_policy: { min_length: number; require_complexity: boolean };
  /** The signed-in owner has not finished or skipped the first-run wizard. */
  setup_wizard_pending: boolean;
};

export type SignOutOptions = { everywhere?: boolean };
export type AuthContextValue = { status: AuthStatus; refresh: () => Promise<void>; signOut: (opts?: SignOutOptions) => Promise<void> };

export const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthGate");
  return ctx;
}

/** The server's answer to a change sent by a role that can only read (rbac.route_denial); a disabled action shows it as its reason. */
export const READ_ONLY_REASON = "Your role is read-only. Ask an admin for the Editor role to change this.";

/** Why creating, starting, re-pointing and editing a serving endpoint is off for a role without code.execute (the server answers 403 with the same permission name). A served model is code the server runs. Stopping, deleting, logs and querying are not affected. */
export const RUN_MODELS_REASON = "Needs the code.execute permission. A served model is code that runs on the server. A workspace administrator can grant it.";

/** Why starting a training run is off for a role without code.execute (the server answers 403 naming the same permission): training starts a process on the server. */
export const TRAIN_MODELS_REASON = "Needs the code.execute permission. Training starts a process on the server. A workspace administrator can grant it.";

/** Why changing the feature store (entities, views, services, materializing, re-applying the repository, starting the feature server) is off for a role without code.execute or catalog.write: each runs Feast on the server. Reading, looking up features and stopping the server are not affected. */
export const FEATURE_STORE_REASON = "Needs the code.execute and catalog.write permissions. Changing the feature store runs Feast on the server. A workspace administrator can grant them.";

/** False for a role that can only read: the server refuses every change it sends unless the person holds catalog.write, sql.execute or admin.manage, so pages disable or hide those actions. */
export function useCanChange(): boolean {
  const held = useAuth().status.user?.permissions;
  return !held || held.includes("catalog.write") || held.includes("sql.execute") || held.includes("admin.manage");
}

/** False when the signed-in person lacks every one of these permissions (or admin.manage), so a page disables the action the server would refuse with 403. With sign-in off every permission is held. */
export function useHasPermission(...keys: string[]): boolean {
  const held = useAuth().status.user?.permissions;
  return !held || held.includes("admin.manage") || keys.some((k) => held.includes(k));
}

/** True when the signed-in person holds this exact permission. Unlike useHasPermission, admin.manage is no stand-in: use it for a permission the server checks on its own (apps.create, shell.execute). With sign-in off every permission is held. */
export function useHeldPermission(key: string): boolean {
  const held = useAuth().status.user?.permissions;
  return !held || held.includes(key);
}

export const UNAUTHORIZED_EVENT = "lakehouse:unauthorized";

/** The sign-in routes answer 401 to a wrong password, code or passkey: that is their answer, not an ended session. Every other 401 (also under /api/auth/, like changing a password or an email) is one. */
const SIGN_IN_PATH = /^\/api\/auth\/(login|passkey\/signin)(\/|\?|$)/;

/**
 * The API lives on another origin (localhost:8000 vs localhost:3000), so browsers only attach the session cookie when a request
 * asks for credentials. Rather than touching every call site, fetch and EventSource default to credentials for API URLs,
 * and any 401 from the API tells the AuthGate to show the login page.
 */
function install() {
  const w = window as typeof window & { __lakehouseAuthPatched?: boolean };
  if (w.__lakehouseAuthPatched) return;
  w.__lakehouseAuthPatched = true;

  const nativeFetch = w.fetch.bind(w);
  w.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    if (!url.startsWith(API)) return nativeFetch(input, init);
    const res = await nativeFetch(input, { credentials: "include", ...init });
    if (res.status === 401 && !SIGN_IN_PATH.test(url.slice(API.length))) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    return res;
  };

  const NativeEventSource = w.EventSource;
  class CredentialedEventSource extends NativeEventSource {
    constructor(url: string | URL, init?: EventSourceInit) {
      super(url, String(url).startsWith(API) ? { withCredentials: true, ...init } : init);
    }
  }
  w.EventSource = CredentialedEventSource;
}

if (typeof window !== "undefined") install();
