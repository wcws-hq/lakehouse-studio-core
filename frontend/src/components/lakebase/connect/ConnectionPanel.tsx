// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Download } from "lucide-react";
import { useState } from "react";
import { API, responseError } from "@/app/lib";
import { Button, Field, Select, toast } from "@/components/shell";
import { CopyField, Panel, Rows } from "@/components/compute/ui";
import { useInstance } from "../context";
import type { ConnectState, Credential } from "./types";
import { CA_FILE_NAME, connectionStrings, formFields } from "./strings";
import { useAction } from "./useAction";

const PLACEHOLDER_USER = "your_user";

/** The CA certificate through the signed-in session, saved as a file (the route answers PEM text, not JSON). */
async function downloadCa(ref: string): Promise<void> {
  const res = await fetch(`${API}/api/lakebase/${ref}/connect/ca.pem`, { credentials: "include" });
  if (!res.ok) throw await responseError(res);
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = CA_FILE_NAME;
  a.click();
  URL.revokeObjectURL(url);
}

export default function ConnectionPanel({ state, credentials }: { state: ConnectState; credentials: Credential[] }) {
  const lb = useInstance();
  const { busy, run } = useAction();
  const usable = credentials.filter((c) => c.state === "active");
  const [picked, setPicked] = useState<string>("");
  const chosen = usable.find((c) => c.name === picked) ?? null;
  const c = state.connection;
  const target = { host: c.host, port: c.port, database: chosen?.database ?? c.database ?? "postgres", user: chosen?.role ?? PLACEHOLDER_USER, sslmode: c.sslmode };
  const verifying = c.sslmode === "verify-full";

  const download = () => void run("ca", async () => {
    try {
      await downloadCa(lb.ref);
    } catch (e) {
      toast.error(e);
      throw e;
    }
  });

  return (
    <Panel title="Connect a client" description="Copy a ready string. The password is never shown here: use the one you saw when the credential was issued."
      actions={c.ca_available && <Button icon={<Download />} loading={busy === "ca"} onClick={download}>Download CA certificate</Button>}>
      <div className="flex flex-col gap-4">
        <Field label="Credential" hint={usable.length === 0 ? "You have no active credential yet. Create one above; the strings then use its user name." : "Choose a credential to fill in its user name and database."}>
          <Select aria-label="Credential" value={picked} onChange={setPicked} className="max-w-[420px]" placeholder="A placeholder user name"
            options={[{ value: "", label: "A placeholder user name" }, ...usable.map((u) => ({ value: u.name, label: u.role, description: `${u.database}, ${u.profile === "read_only" ? "read only" : "read and write"}` }))]} />
        </Field>
        <div className="grid gap-3 md:grid-cols-2">
          {connectionStrings(target).map((s) => <CopyField key={s.key} label={s.label} noun={`${s.label} string`} value={s.value} />)}
        </div>
        <div>
          <div className="mb-1.5 text-[13px] font-medium">DBeaver, pgAdmin, DataGrip</div>
          <Rows rows={formFields(target).map(([k, v]) => [k, <span key={k} className="mono">{v}</span>])} />
        </div>
        <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-1)] p-3 text-[13px] leading-5">
          {verifying ? (
            <>
              <div className="font-medium">Check the server with the CA certificate</div>
              <p className="mt-1 text-[var(--muted)]">
                Download the CA certificate above and save it as <span className="mono">{CA_FILE_NAME}</span> next to your client (or give its full path). With
                <span className="mono"> sslmode=verify-full</span> the client checks that it is talking to this endpoint and that the address you typed is in the certificate
                (<span className="mono">127.0.0.1</span>, <span className="mono">localhost</span>{c.public_hostnames.length > 0 ? ` and ${c.public_hostnames.join(", ")}` : " and any public host names an administrator adds"}).
              </p>
            </>
          ) : (
            <>
              <div className="font-medium">TLS is not required on this endpoint</div>
              <p className="mt-1 text-[var(--muted)]">Clients may connect without encryption. Ask an administrator to require TLS, then use <span className="mono">sslmode=verify-full</span> with the CA certificate.</p>
            </>
          )}
        </div>
      </div>
    </Panel>
  );
}
