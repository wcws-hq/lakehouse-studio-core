// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useParams } from "next/navigation";
import { Rocket } from "lucide-react";
import { Button, Page, PageHeader, SkeletonText } from "@/components/shell";
import { ErrorBox, useFetch } from "../ui";
import { EndpointForm } from "./EndpointForm";
import type { Endpoint } from "./types";
import { servingCrumbs } from "./shared";

/** Loads the endpoint named in the route and shows the edit form. */
export function EditEndpoint() {
  const name = decodeURIComponent(useParams<{ name: string }>().name);
  const { data, error } = useFetch<Endpoint>(`/api/serving/${encodeURIComponent(name)}`);
  if (!data || data.name !== name) {
    return (
      <Page>
        <PageHeader title={`Edit ${name}`} icon={<Rocket />} iconHue="cyan" breadcrumb={servingCrumbs(name)} />
        {error ? <><ErrorBox>{error}</ErrorBox><div className="mt-3"><Button href="/serving">Back to serving endpoints</Button></div></> : <SkeletonText lines={6} />}
      </Page>
    );
  }
  return <EndpointForm endpoint={data} />;
}
