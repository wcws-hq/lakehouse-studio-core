// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Shapes of GET /api/sandbox/status, GET and PUT /api/sandbox/settings (backend/app/routers/sandbox.py) and the plain words shown for them. */

export type SandboxState = "sandboxed" | "best_effort" | "refused";
export type ExecutionSetting = "auto" | "required" | "best_effort";
export type NetworkMode = "egress" | "none";
export type LimitKind = "kernel" | "app";
export type LimitName = "memory_mb" | "tasks" | "cpu_percent" | "scratch_mb";

export type SandboxStatus = {
  state: SandboxState;
  sandboxed: boolean;
  message: string | null;
  // Administrators only from here on.
  setting?: ExecutionSetting;
  mechanism?: "helper" | "none";
  capabilities?: Record<string, boolean> | null;
  required_capabilities?: string[];
  helper_version?: string | null;
  missing?: string[];
  helper_error?: string | null;
  refusal?: string | null;
  warnings?: string[];
  network_mode?: NetworkMode;
  blocked_cidrs?: string[];
  limits?: Record<string, Record<string, number>>;
  loopback_filter?: boolean;
  docs?: string;
  installer?: string;
};

export type Bound = { min: number; max: number; default: Record<string, number> };

export type SandboxSettingsView = {
  settings: { execution_sandbox: ExecutionSetting; network_mode: NetworkMode; blocked_cidrs: string[]; limits: Record<string, Record<string, number>> };
  problem: string | null;
  choices: { execution_sandbox: ExecutionSetting[]; network_mode: NetworkMode[] };
  bounds: Record<string, Bound>;
  state: SandboxStatus;
};

export const SETTINGS_PATH = "/api/sandbox/settings";
export const STATUS_PATH = "/api/sandbox/status";

export const STATE_LABEL: Record<SandboxState, string> = {
  sandboxed: "Enforced",
  best_effort: "Not sandboxed (best effort)",
  refused: "Refusing to run code",
};

export const STATE_EXPLAIN: Record<SandboxState, string> = {
  sandboxed: "Notebooks, jobs and hosted apps run in a sandbox. They see only their own files and the network you allow, with memory and process limits.",
  best_effort: "Code runs without isolation. It can read everything the server's own account can read, including other people's data and the server's secrets.",
  refused: "Nobody can run notebook cells, jobs or hosted apps until the sandbox works or you choose to run without it.",
};

export const EXECUTION_CHOICES: { value: ExecutionSetting; label: string; text: string }[] = [
  { value: "auto", label: "Automatic", text: "Use the sandbox when it is set up. Run without it, with a warning, only when it was never installed." },
  { value: "required", label: "Required", text: "Never run code without a working sandbox. Code is refused until the sandbox is fixed." },
  { value: "best_effort", label: "Best effort", text: "Run code without isolation even when a sandbox is available. Not recommended." },
];

export const NETWORK_CHOICES: { value: NetworkMode; label: string; text: string }[] = [
  { value: "egress", label: "Outbound allowed except internal addresses", text: "Code can reach the internet. Addresses inside this server and its network are blocked." },
  { value: "none", label: "No network", text: "Code cannot make outbound connections, so it cannot download data or packages." },
];

export const CAPABILITIES: { key: string; title: string; text: string }[] = [
  { key: "namespaces", title: "Private file view", text: "Each run sees only its own folders, not the rest of the server's disk." },
  { key: "cgroup_limits", title: "Memory, process and CPU limits", text: "Each run is capped, so one cell cannot take the whole server." },
  { key: "ip_filter", title: "Internal address filter", text: "Blocks the server's own addresses and the cloud metadata address." },
  { key: "socket_bind_filter", title: "Server socket filter", text: "Stops notebook, job and package install code from opening listening ports. Hosted apps have to open their own port, so they are not filtered." },
  { key: "loopback_filter", title: "Loopback filter for apps", text: "Stops apps from reaching other services on this server. Needs nftables and is optional." },
  { key: "dynamic_user", title: "Throwaway accounts", text: "Each run uses a fresh account, so runs cannot touch each other's files." },
];

export const LIMIT_KINDS: { kind: LimitKind; title: string; text: string }[] = [
  { kind: "kernel", title: "Notebook and job limits", text: "Applies to each notebook kernel and job task." },
  { kind: "app", title: "Hosted app limits", text: "Applies to each running app." },
];

export const LIMIT_FIELDS: { name: LimitName; title: string; unit: string }[] = [
  { name: "memory_mb", title: "Memory", unit: "MB" },
  { name: "tasks", title: "Processes and threads", unit: "tasks" },
  { name: "cpu_percent", title: "CPU", unit: "% (100 is one core)" },
  { name: "scratch_mb", title: "Scratch disk", unit: "MB" },
];

/** Quick check of a network range before it is sent. The server decides: it accepts the same forms and rejects a range that covers every address. */
export function cidrProblem(text: string): string | null {
  const [addr, bits, extra] = text.trim().split("/");
  if (!addr || extra !== undefined) return "Write a range like 10.0.0.0/8 or fd00::/8.";
  const v4 = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(addr);
  const v6 = !v4 && addr.includes(":") && /^[0-9a-fA-F:.]+$/.test(addr) && !/:::|(::.*::)/.test(addr);
  if (!v4 && !v6) return "Write a range like 10.0.0.0/8 or fd00::/8.";
  if (v4 && v4.slice(1).some((n) => Number(n) > 255)) return "Each part of an IPv4 address is from 0 to 255.";
  if (bits !== undefined) {
    if (!/^\d{1,3}$/.test(bits) || Number(bits) > (v4 ? 32 : 128)) return `The prefix after the slash is from 0 to ${v4 ? 32 : 128}.`;
    if (Number(bits) === 0) return "A range that covers every address is not allowed. Use No network instead.";
  }
  return null;
}
