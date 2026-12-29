// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { Segmented } from "@/components/ml/ui";
import type { ConfigCtx } from "../ConfigEditorFrame";
import type { Taxonomy } from "../types";
import { BehaviorPanel } from "./BehaviorPanel";
import { EnginePanel } from "./EnginePanel";
import { LabelsPanel } from "./LabelsPanel";
import type { NodePath } from "./tree";

type Section = "labels" | "behavior" | "engine";

/**
 * The visual editor of a taxonomy: Labels (tree and inspector), Behavior (taxonomy settings and the unknown policy) and Engine (how
 * documents are classified). Selection and expanded groups live here so they survive switching between the sections.
 */
export function TaxonomyEditor({ ctx }: { ctx: ConfigCtx<Taxonomy> }) {
  const [section, setSection] = useState<Section>("labels");
  const [selected, setSelected] = useState<NodePath | null>(null);
  const [collapsed, setCollapsed] = useState<ReadonlySet<string>>(new Set());
  return (
    <div className="flex flex-col gap-4">
      <div>
        <Segmented<Section> value={section} onChange={setSection}
          options={[{ value: "labels", label: "Labels" }, { value: "behavior", label: "Behavior" }, { value: "engine", label: "Engine" }]} />
      </div>
      {section === "labels" && <LabelsPanel ctx={ctx} selected={selected} onSelect={setSelected} collapsed={collapsed} onCollapsed={setCollapsed} />}
      {section === "behavior" && <BehaviorPanel ctx={ctx} />}
      {section === "engine" && <EnginePanel ctx={ctx} />}
    </div>
  );
}
