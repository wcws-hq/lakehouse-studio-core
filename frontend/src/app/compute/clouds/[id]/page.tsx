// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useParams } from "next/navigation";
import { useFetch } from "@/components/admin/ui";
import type { Connection } from "@/components/cloud/types";
import CloudConnectionPage from "@/components/cloud/host/CloudConnectionPage";
import HostDetailPage from "@/components/cloud/host/HostDetailPage";
import { DetailPlaceholder } from "@/components/cloud/host/shared";

export default function Page() {
  const { id } = useParams<{ id: string }>();
  const connection = useFetch<Connection>(`/api/clouds/${encodeURIComponent(id)}`);
  const c = connection.data;

  if (!c) return <DetailPlaceholder error={connection.error} />;
  return c.provider === "custom"
    ? <HostDetailPage connection={c} onConnectionChange={connection.reload} />
    : <CloudConnectionPage connection={c} onChanged={connection.reload} />;
}
