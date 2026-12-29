// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { ScrollText, ShieldCheck } from "lucide-react";
import { Tabs } from "@/components/shell";
import { Card } from "@/components/quality/shared";
import { usePiiAccess } from "@/components/quality/pii/access";
import { CertificateDialog, CertificateList, VerifyCard } from "@/components/quality/pii/Certificates";
import ErasureWizard from "@/components/quality/pii/ErasureWizard";

type View = "forget" | "certificates";

export default function ErasurePage() {
  const { canErase } = usePiiAccess();
  const [view, setView] = useState<View>("forget");
  const [open, setOpen] = useState<string | null>(null);
  const [version, setVersion] = useState(0);
  return (
    <div>
      <Tabs<View> value={view} onChange={setView} className="mb-4" tabs={[{ value: "forget", label: "Forget a subject" }, { value: "certificates", label: "Certificates" }]} />
      {view === "forget" ? (
        <ErasureWizard canErase={canErase} onIssued={(c) => { setVersion((v) => v + 1); setOpen(c.id); }} />
      ) : (
        <div className="flex flex-col gap-4">
          <Card title="Erasure certificates" icon={<ScrollText />} hue="violet" hint="One per erasure: the tables, the counts and the statements, never the identifier." flush>
            <CertificateList key={version} onOpen={setOpen} />
          </Card>
          <Card title="Verify an identifier" icon={<ShieldCheck />} hue="emerald">
            <VerifyCard />
          </Card>
        </div>
      )}
      {open && <CertificateDialog id={open} canErase={canErase} onClose={() => setOpen(null)} onChanged={() => setVersion((v) => v + 1)} />}
    </div>
  );
}
