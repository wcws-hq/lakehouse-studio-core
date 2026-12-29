// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect, useState } from "react";
import { api } from "@/app/lib";
import type { Connection, Region } from "./types";

export type Catalog<T> = { data: T | null; error: string | null; loading: boolean };

/** Fetch `path` once per distinct value. Results belonging to a previous path are never returned, so a changed filter cannot show stale options. */
export function useCatalog<T>(path: string | null): Catalog<T> {
  const [state, setState] = useState<{ path: string; data: T | null; error: string | null } | null>(null);
  useEffect(() => {
    if (!path) return;
    let alive = true;
    api<T>(path)
      .then((data) => { if (alive) setState({ path, data, error: null }); })
      .catch((e: Error) => { if (alive) setState({ path, data: null, error: e.message }); });
    return () => { alive = false; };
  }, [path]);
  const current = path !== null && state?.path === path ? state : null;
  return { data: current?.data ?? null, error: current?.error ?? null, loading: path !== null && current === null };
}

export type RegionList = { label: string; regions: Region[] };

export function regionLabel(r: Region): string {
  const base = r.name === r.id ? r.id : `${r.name} (${r.id})`;
  return r.location ? `${base}, ${r.location}` : base;
}

/** The default region, zone or location configured on a connection (AWS region, GCP zone, Azure location), if any. */
export function configuredPlace(c: Connection): string | undefined {
  return [c.config.region, c.config.zone, c.config.location].find((v): v is string => typeof v === "string" && v !== "");
}

export function formatPrice(price: number | null | undefined): string {
  if (price == null) return "-";
  return `$${price < 1 ? price.toFixed(4) : price.toFixed(2)}`;
}
