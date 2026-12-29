// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type AccountSettings = {
  account_name: string;
  session_idle_hours: number;
  session_absolute_days: number;
  mfa_required: boolean;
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
  invite_expiry_days: number;
  access_requests_enabled: boolean;
  access_requests_default_role: string;
  access_requests_allowed_domains: string[];
  access_requests_daily_cap: number;
  access_requests_retention_days: number;
};

/** The uploaded sign-in logo; `url` is an API path (prefix it with API) or null when none is set. */
export type AccountLogo = { set: boolean; url: string | null; bytes: number };

export type MailServer = { configured: boolean; masked: string | null };

export type AccountAdmin = { id: string; username: string; display_name: string; active: boolean; is_owner: boolean };

export type SsoSummary = {
  oidc: { enabled: boolean; name: string; issuer: string };
  saml: { id: string; name: string; provider: string; enabled: boolean }[];
};

export type AccountSettingsView = {
  settings: AccountSettings;
  admins: AccountAdmin[];
  sso: SsoSummary;
  logo: AccountLogo;
};

export type IpListType = "ALLOW" | "BLOCK";

/** One IP access list as `/api/2.0/ip-access-lists` returns it (times in milliseconds; the `*_name` fields are ours, the ids are user ids). */
export type IpAccessList = {
  list_id: string;
  label: string;
  ip_addresses: string[];
  address_count: number;
  list_type: IpListType;
  enabled: boolean;
  created_at: number;
  created_by: string;
  created_by_name: string;
  updated_at: number;
  updated_by: string;
  updated_by_name: string;
};

/** `GET /api/account/ip-access`: the lists, the master switch and the caller's own address. */
export type IpAccessOverview = {
  enabled: boolean;
  /** True while at least one enabled list is being enforced (the switch is on and a list is enabled). */
  active: boolean;
  your_ip: string;
  your_ip_allowed: boolean;
  lists: IpAccessList[];
  values: number;
  limits: { max_values: number; max_lists: number };
};

/** `POST /api/account/ip-access/preview`: what saving an edit would do. `errors[].index` counts the entries sent, from 0. */
export type IpAccessPreview = {
  entries: string[];
  errors: { index: number; message: string }[];
  values: number;
  max_values: number;
  over_quota: boolean;
  lockout: boolean;
  your_ip: string;
};

/** Where single sign-on is configured: the same identity store serves every workspace, so this one page covers the account. */
export const AUTHENTICATION_SETTINGS_HREF = "/settings/workspace/security/authentication";
