// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { notFound } from "next/navigation";
import { FreshOnReturn } from "@/components/freshOnReturn";
import PipelineForm from "@/components/ingestion/PipelineForm";
import UploadWizard from "@/components/ingestion/UploadWizard";
import VolumeUpload from "@/components/ingestion/VolumeUpload";
import type { Kind } from "@/components/ingestion/types";

const KINDS: Kind[] = ["upload", "database", "rest", "cloud", "folder"];

export default async function NewPipelinePage({ params, searchParams }: { params: Promise<{ kind: string }>; searchParams: Promise<{ dialect?: string }> }) {
  const { kind } = await params;
  const { dialect } = await searchParams;
  if (kind === "volume") return <VolumeUpload />;
  if (!KINDS.includes(kind as Kind)) notFound();
  return <FreshOnReturn>{kind === "upload" ? <UploadWizard /> : <PipelineForm kind={kind as Kind} dialect={dialect} />}</FreshOnReturn>;
}
