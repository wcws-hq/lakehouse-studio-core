// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { UserPlus } from "lucide-react";
import { api } from "@/app/lib";
import { Avatar } from "@/components/admin/SettingsShell";
import { ConfirmDialog, Modal, Select, useFetch } from "@/components/admin/ui";
import { useAuth } from "@/components/auth/session";
import { Badge, Button, EmptyState, Table, toast, type Column } from "@/components/shell";
import type { AccountPrincipal } from "./IdentityTypes";
import type { AccountAdmin } from "./SettingsTypes";

function GrantDialog({ admins, onClose, onGranted }: { admins: AccountAdmin[]; onClose: () => void; onGranted: () => void }) {
  const users = useFetch<AccountPrincipal[]>("/api/account/users");
  const candidates = (users.data ?? []).filter((u) => u.active && !admins.some((a) => a.id === u.id));
  const [pick, setPick] = useState("");
  const [busy, setBusy] = useState(false);

  async function grant() {
    setBusy(true);
    try {
      await api(`/api/account/users/${pick}`, { method: "PATCH", body: JSON.stringify({ account_admin: true }) });
      toast.success("Account admin role granted");
      onGranted();
      onClose();
    } catch (e) {
      toast.error(e);
      setBusy(false);
    }
  }

  return (
    <Modal title="Grant the account admin role" onClose={onClose} width={520}
      footer={<><Button onClick={onClose} disabled={busy}>Cancel</Button><Button variant="primary" loading={busy} disabled={!pick} onClick={() => void grant()}>Grant</Button></>}>
      <div>Account admins manage workspaces, metastores, users, groups, service principals and the policies on this page.</div>
      <Select label="User" className="w-full" value={pick} onChange={setPick}
        options={[{ value: "", label: users.data ? (candidates.length ? "Choose a user" : "Every active user is already an admin") : "Loading..." },
          ...candidates.map((u) => ({ value: u.id, label: u.display_name && u.display_name !== u.username ? `${u.display_name} (${u.username})` : u.username }))]} />
    </Modal>
  );
}

/** Who administers the account. The owner always does. */
export default function SettingsAdmins({ admins, onChanged }: { admins: AccountAdmin[]; onChanged: () => void }) {
  const { status } = useAuth();
  const [granting, setGranting] = useState(false);
  const [revoking, setRevoking] = useState<AccountAdmin | null>(null);

  const columns: Column<AccountAdmin>[] = [
    { key: "name", header: "Name", width: "34%", cell: (a) => (
      <span className="flex min-w-0 items-center gap-2"><Avatar name={a.display_name || a.username} /><span className="truncate font-medium">{a.display_name}</span>{a.is_owner && <Badge tone="warn">Owner</Badge>}</span>
    ) },
    { key: "email", header: "Email", cell: (a) => <span title={a.username}>{a.username}</span> },
    { key: "actions", header: <span className="sr-only">Actions</span>, width: "120px", align: "right", cell: (a) => (
      <Button variant="danger" size="sm" disabled={a.is_owner || a.id === status.user?.id} title={a.is_owner ? "The owner always administers the account" : a.id === status.user?.id ? "You cannot revoke your own role" : undefined}
        onClick={() => setRevoking(a)}>Revoke</Button>
    ) },
  ];

  return (
    <div className="py-3">
      <div className="mb-3 flex items-center gap-3 px-1">
        <Badge>{admins.length} {admins.length === 1 ? "admin" : "admins"}</Badge>
        <Button className="ml-auto" icon={<UserPlus />} onClick={() => setGranting(true)}>Grant admin role</Button>
      </div>
      <Table<AccountAdmin> columns={columns} rows={admins} rowKey={(a) => a.id}
        empty={<EmptyState compact art="list" title="No account admins" description="Grant the role to a user to let them manage the account." />} />
      {granting && <GrantDialog admins={admins} onClose={() => setGranting(false)} onGranted={onChanged} />}
      {revoking && (
        <ConfirmDialog title="Revoke the account admin role" confirmLabel="Revoke" danger onClose={() => setRevoking(null)}
          body={<><b>{revoking.username}</b> will no longer manage the account. Their workspace roles do not change.</>}
          onConfirm={async () => { await api(`/api/account/users/${revoking.id}`, { method: "PATCH", body: JSON.stringify({ account_admin: false }) }); toast.success("Account admin role revoked"); onChanged(); }} />
      )}
    </div>
  );
}
