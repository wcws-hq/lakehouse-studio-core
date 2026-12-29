// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useMemo } from "react";
import { useEnvironment } from "@/components/env/envStore";
import { inputCls, PickList, Select } from "../ui";
import { badAddresses, type RateClass } from "./scopes";

export type Limits = { ips: string; environments: string[]; rateClass: string };

type Props = {
  value: Limits;
  onChange: (v: Limits) => void;
  rateClasses: RateClass[];
  /** Environments the token may be limited to; null offers every environment of the workspace. */
  environmentChoices?: string[] | null;
  ipHint?: string;
  environmentHint?: string;
};

/** Optional limits on where a token works: allowed addresses, allowed environments and how fast it may call the API. */
export function LimitsFields({ value, onChange, rateClasses, environmentChoices = null, ipHint, environmentHint }: Props) {
  const { items, managed } = useEnvironment();
  const bad = badAddresses(value.ips);
  const rate = rateClasses.find((r) => r.id === value.rateClass);
  const options = useMemo(() => (environmentChoices ?? items.map((e) => e.slug)).map((slug) => {
    const env = items.find((e) => e.slug === slug);
    return { id: slug, label: env?.name ?? slug, sub: slug };
  }), [environmentChoices, items]);

  return (
    <div className="space-y-4">
      <label className="block">
        <span className="mb-1 block text-[13px] font-semibold">Allowed IP addresses</span>
        <textarea className={`${inputCls} h-auto min-h-[72px] py-2 font-mono`} rows={3} placeholder={"203.0.113.7\n10.0.0.0/8"} value={value.ips} aria-invalid={bad.length > 0}
          onChange={(e) => onChange({ ...value, ips: e.target.value })} />
        <span className="mt-1 block text-xs text-[var(--muted)]">{ipHint ?? "One address or CIDR range per line. Leave empty to allow any address."}</span>
        {bad.length > 0 && <span role="alert" className="mt-1 block text-xs text-[var(--err)]">Not an IP address or range: {bad.join(", ")}.</span>}
      </label>

      {(managed || environmentChoices) && (
        <div>
          <div className="mb-1 text-[13px] font-semibold">Allowed environments</div>
          <PickList items={options} selected={value.environments} onChange={(environments) => onChange({ ...value, environments })} placeholder="Filter environments" />
          <div className="mt-1 text-xs text-[var(--muted)]">{environmentHint ?? "Leave all unticked to allow every environment."}</div>
        </div>
      )}

      <div>
        <div className="mb-1 text-[13px] font-semibold">Rate limit</div>
        <Select label="Rate limit" className="w-[220px]" value={value.rateClass} onChange={(rateClass) => onChange({ ...value, rateClass })}
          options={rateClasses.map((r) => ({ value: r.id, label: r.label }))} />
        {rate && <div className="mt-1 text-xs text-[var(--muted)]">{rate.description}</div>}
      </div>
    </div>
  );
}
