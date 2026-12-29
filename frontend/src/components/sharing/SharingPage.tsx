// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useSearchParams } from "next/navigation";
import { Share2 } from "lucide-react";
import { Button, Tabs, copyText } from "@/components/shell";
import { useAsync } from "@/components/catalog/ui";
import ActivityPanel from "./ActivityPanel";
import { sharing, sharingHref, type Info } from "./api";
import { Mono } from "./parts";
import RecipientsPanel from "./RecipientsPanel";
import ShareDetail from "./ShareDetail";
import SharesPanel from "./SharesPanel";

const TABS = [
  { value: "shares", label: "Shares", href: sharingHref() },
  { value: "recipients", label: "Recipients", href: sharingHref("recipients") },
  { value: "activity", label: "Activity", href: sharingHref("activity") },
] as const;

/** Delta Sharing provider: publish Delta tables of this workspace to anyone with a client for the open protocol. */
export default function SharingPage() {
  const params = useSearchParams();
  const tab = params.get("tab") === "recipients" ? "recipients" : params.get("tab") === "activity" ? "activity" : "shares";
  const shareId = params.get("share");
  const info = useAsync(() => sharing<Info>("/info"), "sharing-info");
  return (
    <div className="pt-4">
      <header className="mb-1 flex items-center gap-3">
        <Share2 size={20} className="text-[var(--muted)]" />
        <h1 className="text-[22px] font-semibold leading-7">Delta Sharing (open protocol)</h1>
      </header>
      <p className="mb-3 flex flex-wrap items-center gap-2 text-[var(--muted)]">
        Share Delta tables of this workspace with any client that speaks the protocol. Endpoint
        {info.data ? <><Mono>{info.data.endpoint}</Mono><Button size="sm" variant="ghost" onClick={() => void copyText(info.data!.endpoint, "Endpoint")}>Copy</Button></> : null}
      </p>
      <div className="mb-4"><Tabs tabs={[...TABS]} value={tab} /></div>
      {tab === "recipients" ? <RecipientsPanel /> : tab === "activity" ? <ActivityPanel /> : shareId ? <ShareDetail key={shareId} id={shareId} /> : <SharesPanel />}
    </div>
  );
}
