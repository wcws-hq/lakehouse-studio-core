// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type MfaMethod = "totp" | "passkey" | "recovery";

/** Answer of POST /api/auth/login: a signed-in user view, or a request for a second factor. */
export type LoginResponse =
  | { mfa_required?: false }
  | { mfa_required: true; mfa_token: string; methods: MfaMethod[]; can_trust_device: boolean };

export type MfaChallenge = { token: string; methods: MfaMethod[]; canTrustDevice: boolean };

/** Answer of GET /api/auth/discover. */
export type IdpConnection = { kind: "saml" | "oidc"; id: string; name: string };

/** The signed-in user view that passkey sign-in answers with (only the fields the login page reads). */
export type SignedInUser = { id?: string; username?: string };
