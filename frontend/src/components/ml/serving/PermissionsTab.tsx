// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ShieldCheck } from "lucide-react";
import { ObjectAccessButton } from "@/components/rbac/ObjectAccessDialog";
import { Card } from "../ui";

/** Who may view, query or manage the endpoint. Saved lists are enforced by the API on every request. */
export function PermissionsTab({ name }: { name: string }) {
  return (
    <Card title="Who can use this endpoint" icon={<ShieldCheck />} hue="amber" className="max-w-[780px]">
      <p className="mb-4 text-[var(--muted)]">
        Can view: see the endpoint and its logs and metrics. Can query: also send requests to it. Can manage: also edit, start, stop, delete and change permissions.
        Once anyone is listed, only listed users and groups, plus workspace admins, have access.
      </p>
      <ObjectAccessButton kind="serving-endpoint" objectId={name} title={name} />
    </Card>
  );
}
