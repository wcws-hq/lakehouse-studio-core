// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ErrorBanner, useFetch } from "@/components/admin/ui";
import { useAiAccess } from "../access";
import BundlePanel from "./BundlePanel";
import ErasePanel from "./ErasePanel";
import KeyRotationPanel from "./KeyRotationPanel";
import MigrationPanel, { useJob } from "./MigrationPanel";
import ProviderPanel from "./ProviderPanel";
import StatusPanel from "./StatusPanel";
import type { ProtectionStatus, ProviderView } from "./types";
import VerifyPanel from "./VerifyPanel";
import { Notice, PanelSkeleton } from "./ui";

/** Encryption at rest for AI content: status, coverage, migration, verifier, key rotation, key provider, erase and recovery bundle. */
export default function EncryptionTab() {
  const { canManage } = useAiAccess();
  const status = useFetch<ProtectionStatus>("/api/ai-protection/status");
  const provider = useFetch<ProviderView>(canManage ? "/api/ai-protection/provider" : null);
  const { reload: reloadStatus } = status;
  const { reload: reloadProvider } = provider;
  const { job, error: jobError, adopt } = useJob(reloadStatus);
  const changed = () => { reloadStatus(); reloadProvider(); };

  return (
    <div className="flex flex-col gap-4">
      <Notice title="What encryption at rest does and does not protect">
        It seals AI chats, runs, traces and decision records on disk, so a copied database file, a backup or a stray log shows only ciphertext, and an administrator cannot read a person&apos;s content without an audited legal access grant.
        It does not hide content from code running as the service user. Editors run code on this server as that user, so they can read the key files and the running process, and anyone who can run code here can unseal what the server can unseal.
        For stronger separation, keep the master key in a cloud KMS or Vault and limit who may run code on the server.
      </Notice>
      {status.error && <ErrorBanner>{status.error}</ErrorBanner>}
      {!status.data && !status.error && <PanelSkeleton label="Loading encryption status" rows={6} />}
      {status.data && (
        <>
          <StatusPanel status={status.data} canManage={canManage} onChanged={changed} />
          <MigrationPanel job={job} error={jobError} adopt={adopt} canManage={canManage} />
          <VerifyPanel canManage={canManage} />
          <KeyRotationPanel status={status.data} job={job} adopt={adopt} canManage={canManage} onChanged={changed} />
          {canManage && <ProviderPanel view={provider.data} error={provider.error} canManage={canManage} onChanged={changed} />}
          <ErasePanel canManage={canManage} onChanged={changed} />
          <BundlePanel canManage={canManage} onChanged={changed} />
        </>
      )}
    </div>
  );
}
