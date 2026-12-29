// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useParams } from "next/navigation";
import { ConfigEditorFrame, type FrameTab } from "../ConfigEditorFrame";
import type { Policy } from "../types";
import { PolicyEditor } from "./PolicyEditor";
import { SimulateTab } from "./SimulateTab";

const TABS: FrameTab<Policy>[] = [{ value: "simulate", label: "Simulate", render: (ctx) => <SimulateTab ctx={ctx} /> }];

/** `/docintel/<project>/policies/<id>`: the rule editor in the shared configuration frame, with a Simulate tab to try the draft on documents and facts. */
export function PolicyEditorPage() {
  const { id } = useParams<{ id: string }>();
  return <ConfigEditorFrame<Policy> kind="policy" id={decodeURIComponent(id)} editor={(ctx) => <PolicyEditor ctx={ctx} />} tabs={TABS} />;
}
