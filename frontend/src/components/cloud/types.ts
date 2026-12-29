// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type ProviderId = "aws" | "gcp" | "azure" | "digitalocean" | "hetzner" | "linode" | "vultr" | "custom";

export type FieldSpec = {
  key: string;
  label: string;
  type: "string" | "password" | "textarea" | "select" | "int" | "bool";
  required: boolean;
  secret: boolean;
  help: string;
  placeholder: string;
  default: string | number | boolean | null;
  options: { value: string; label: string }[] | null;
  when: { key: string; equals: string | number | boolean } | null;
  advanced: boolean;
};

export type ProviderInfo = {
  id: ProviderId;
  label: string;
  service: string;
  kind: "cloud" | "vps" | "ssh";
  description: string;
  docs: string;
  fields: FieldSpec[];
  permissions: string[];
  location_label: string;
  supports_instances: boolean;
  custom_disk: boolean;
};

type SecretView = { set: boolean; hint: string; reference?: string | null };

export type Connection = {
  id: string;
  name: string;
  provider: ProviderId;
  label: string;
  service: string;
  kind: ProviderInfo["kind"];
  location_label: string;
  config: Record<string, string | number | boolean>;
  secrets: Record<string, SecretView>;
  status: "valid" | "invalid" | "unverified";
  identity: string | null;
  status_detail: string | null;
  validated_at: string | null;
  source: { connection_id: string; connection_name: string; provider: ProviderId; region: string; instance_id: string } | null;
  created_by: string;
  created_at: string;
  updated_at: string;
};

export type ValidationResult = { ok: boolean; verified: boolean; identity: string | null; detail: string; warnings: string[]; code: string | null };

export type Region = { id: string; name: string; location: string | null };

export type MachineType = {
  id: string;
  name: string;
  vcpus: number;
  memory_gb: number;
  price_hourly: number | null;
  currency: string;
  arch: string;
  description: string;
  disk_gb: number | null;
};

export type CloudImage = { id: string; name: string; description: string; os: string; version: string; default: boolean; min_disk_gb: number | null };

export type InstanceState = "pending" | "running" | "stopping" | "stopped" | "terminating" | "terminated" | "unknown";

export type CloudInstance = {
  id: string;
  name: string;
  state: InstanceState;
  region: string;
  machine_type: string;
  public_ip: string | null;
  private_ip: string | null;
  created_at: string | null;
  tags: Record<string, string>;
  disk_gb: number | null;
  vcpus: number | null;
  memory_gb: number | null;
  price_hourly: number | null;
  image: string | null;
  ssh_user: string | null;
  managed: boolean;
  connection_id: string;
  connection_name: string;
  provider: ProviderId;
  host_id: string | null;
};

export type InstanceList = { instances: CloudInstance[]; errors: { connection_id: string; connection_name: string; message: string }[] };

export type Estimate = { hourly: number | null; daily: number | null; monthly: number | null; currency: string; note: string };

export type LaunchBody = {
  connection_id: string;
  name: string;
  region: string;
  machine_type: string;
  image: string | null;
  disk_gb: number;
  allowed_cidr: string;
  extra_ports: number[];
  ssh_private_key: string | null;
  ssh_passphrase: string | null;
  register_host: boolean;
};

export type HostKey = { key_type: string; fingerprint: string; pinned_at: string; pinned_by: string; mode: "manual" | "tofu" };

export type HostState = "unknown" | "online" | "offline" | "key_unpinned" | "key_changed" | "auth_failed";

export type WorkerComponent = { installed: boolean; version: string | null; path?: string | null; port?: number; database?: string; user?: string; engine?: string };

type VerifyCheck = { name: string; ok: boolean; detail: string };

type Worker = {
  components: { duckdb?: WorkerComponent; postgres?: WorkerComponent; spark?: WorkerComponent };
  bootstrapped_at: string | null;
  last_verified: { at: string; ok: boolean; checks: VerifyCheck[] } | null;
};

/** Where the host is and how this server signs in (`address`, `port`, `user`, `auth_method`, `trust_on_first_use`) is sent only to people who hold engines.manage. */
export type Host = {
  id: string;
  name: string;
  address?: string;
  port?: number;
  user?: string;
  auth_method?: "key" | "password";
  bastion: { host: string; port: number; user: string } | null;
  host_key: HostKey | null;
  bastion_host_key: HostKey | null;
  trust_on_first_use?: boolean;
  state: HostState;
  state_detail: string | null;
  latency_ms: number | null;
  checked_at: string | null;
  status: Connection["status"];
  source: Connection["source"];
  worker: Worker | null;
  engine: string | null;
  engine_status: string | null;
  capabilities: HostCapabilities;
  created_at: string;
};

export type HostCapabilities = { shell: boolean; dbt: boolean; duckdb: boolean; postgres: boolean; spark: boolean; ready: boolean; reason: string | null };

export type HostKeyScan = { role: "target" | "bastion"; type: string; fingerprint: string; pinned: HostKey | null; matches: boolean | null };

export type HostTest = { ok: boolean; code: string | null; detail: string; latency_ms: number | null; uname: string | null; user: string | null };

export type BootstrapComponent = "duckdb" | "postgres" | "spark";

export type BootstrapRun = {
  id: number;
  connection_id: string;
  components: BootstrapComponent[];
  status: "running" | "success" | "failed" | "cancelled";
  started_at: string;
  ended_at: string | null;
  error: string | null;
  actor: string;
};

export type BootstrapPoll = { run: BootstrapRun; log: string; next_offset: number };

export type TunnelInfo = { id: string; local_host: string; local_port: number; remote_host: string; remote_port: number; opened_at: string; purpose: "engine" | "manual"; connections: number };

export type DbtProfiles = { profiles: { id: string; label: string; yaml: string; note: string }[] };

export type JobTarget = { id: string; name: string; capabilities: HostCapabilities };
