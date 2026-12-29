// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** GET /api/auth/invites/{token}: what a person sees before accepting. */
export type Invite = {
  email: string;
  org_name: string;
  invited_by: string;
  /** Epoch seconds (the account APIs use them everywhere) or an ISO date string. */
  expires_at: number | string;
  roles: string[];
  /** Set when the account only lets this person in through an identity provider. */
  sso: { kind: "oidc" | "saml"; id: string; name: string } | null;
  password_allowed: boolean;
};
