// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Cloud, CloudCog, Cloudy, Droplets, HardDrive, Server, ServerCog, SquareTerminal } from "lucide-react";
import type { ReactNode } from "react";
import { IconTile, type Hue } from "@/components/shell";
import type { ProviderId } from "./types";

const LOOK: Record<ProviderId, { icon: ReactNode; hue: Hue }> = {
  aws: { icon: <Cloud />, hue: "amber" },
  gcp: { icon: <CloudCog />, hue: "blue" },
  azure: { icon: <Cloudy />, hue: "cyan" },
  digitalocean: { icon: <Droplets />, hue: "violet" },
  hetzner: { icon: <Server />, hue: "rose" },
  linode: { icon: <ServerCog />, hue: "emerald" },
  vultr: { icon: <HardDrive />, hue: "blue" },
  custom: { icon: <SquareTerminal />, hue: "emerald" },
};

/** Icon and hue that stand for a cloud provider or an SSH host, so every list, dialog and header shows the same mark. */
export function providerLook(id: ProviderId): { icon: ReactNode; hue: Hue } {
  return LOOK[id];
}

export function ProviderTile({ id, size = "md" }: { id: ProviderId; size?: "xs" | "sm" | "md" | "lg" }) {
  const look = LOOK[id];
  return <IconTile icon={look.icon} hue={look.hue} size={size} />;
}
