// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** What GET /api/lakebase/{instance}/connect and the credential routes answer (see backend/app/routers/lakebase_connect.py). */

export type PoolMode = "transaction" | "session";
export type TlsMode = "require" | "prefer" | "allow";
export type EndpointState = "running" | "stopped" | "starting" | "failed" | "unavailable";
export type CredentialState = "active" | "expired" | "revoked" | "pending";
export type Profile = "read_only" | "read_write";
export type CredentialKind = "password" | "token";

export type PoolerSettings = {
  enabled: boolean;
  pool_mode: PoolMode;
  default_pool_size: number;
  max_client_conn: number;
  server_idle_timeout: number;
  client_idle_timeout: number;
  query_timeout: number;
  tls_mode: TlsMode;
  expose: boolean;
  hostnames: string[];
};

export type Exposure = {
  requested: boolean;
  effective: boolean;
  public_bind: string | null;
  public_bind_variable: string;
  problem: string | null;
  blockers: string[];
  firewall: string[];
};

export type Policy = {
  min_password_length: number;
  max_active_per_user: number;
  max_addresses: number;
  token_min_minutes: number;
  token_max_minutes: number;
  password_max_minutes: number;
  default_connection_limit: number;
  max_connection_limit: number;
  profiles: Profile[];
  kinds: CredentialKind[];
  limits: Record<"default_pool_size" | "max_client_conn" | "server_idle_timeout" | "client_idle_timeout" | "query_timeout", [number, number]>;
};

export type ConnectState = {
  instance: string;
  connection: {
    host: string;
    port: number;
    database: string | null;
    exposed: boolean;
    tls_mode: TlsMode;
    sslmode: string;
    ca_available: boolean;
    pooling_mode: PoolMode;
    public_hostnames: string[];
  };
  your_address: string | null;
  manager: boolean;
  policy: Policy;
  state: EndpointState;
  detail: string;
  /** Plain-words limits of the installed PgBouncer (empty when there are none). */
  notes: string[];
  enabled: boolean;
  tool: { found: boolean; version: string | null; install: { macos: string; ubuntu: string; note: string } };
  tls: { ca_fingerprint_sha256: string; ca_expires_at: string; server_expires_at: string; server_days_left: number; hostnames: string[] } | null;
  /** Administrators only. */
  settings?: PoolerSettings;
  exposure?: Exposure;
  pid?: number | null;
  last_error?: string | null;
  restarts?: number;
};

export type Credential = {
  name: string;
  role: string;
  owner_id: string;
  owner: string;
  kind: CredentialKind;
  profile: Profile;
  database: string;
  schemas: string[];
  allowed_addresses: string[];
  lifetime_minutes: number | null;
  expires_at: string | null;
  connection_limit: number;
  state: CredentialState;
  created_at: string;
  last_rotated: string | null;
  revoked_at: string | null;
  last_used_at: string | null;
};

export type CredentialPage = { credentials: Credential[]; total: number; page: number; page_size: number; counts: Record<CredentialState, number> };

/** The answer of create and rotate: `secret` is the only time the password is shown (null when the person chose it). */
export type Issued = { credential: Credential; secret: string | null; created?: boolean; pooler_synced: boolean };
