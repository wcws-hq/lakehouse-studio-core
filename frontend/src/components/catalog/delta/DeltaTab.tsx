// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import MaintenanceSchedule from "@/components/quality/maintenance/MaintenanceSchedule";
import { Button } from "@/components/shell";
import { getEngine, type Overview } from "../api";
import { ErrorBox, Loading, useAsync } from "../ui";
import { delta, type DeltaDetails } from "./api";
import ColumnsPanel from "./ColumnsPanel";
import Maintenance from "./Maintenance";
import MergeForm from "./MergeForm";
import SchemaPanel from "./SchemaPanel";
import WriteForm from "./WriteForm";

/** Delta operations: write, merge, maintenance, schema evolution and the change data feed. */
export default function DeltaTab({ ov, onChanged }: { ov: Overview; onChanged: () => void }) {
  const d = useAsync(() => delta<DeltaDetails>(ov, ""), ov.fqn);
  const changed = () => { d.reload(); onChanged(); };
  if (d.error) return <div className="flex flex-col items-start gap-3"><ErrorBox message={d.error} /><Button onClick={d.reload}>Retry</Button></div>;
  if (!d.data) return <Loading />;
  return (
    <div>
      <WriteForm ov={ov} onChanged={changed} />
      <MergeForm ov={ov} onChanged={changed} />
      <Maintenance ov={ov} onChanged={changed} />
      <MaintenanceSchedule fqn={ov.fqn} engine={getEngine()} onChanged={changed} />
      <ColumnsPanel ov={ov} details={d.data} onChanged={changed} />
      <SchemaPanel ov={ov} cdf={d.data.change_data_feed} feedSince={d.data.change_data_feed_since} canManage={d.data.can_manage} onChanged={changed} />
    </div>
  );
}
