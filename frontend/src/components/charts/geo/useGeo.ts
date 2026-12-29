// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import type { MapSpec } from "../spec";
import { loadGeo, type GeoIndex } from "./regions";

type Geometry = MapSpec["geometry"];
type Loaded = { geometry: Geometry; geo: GeoIndex | null; failed: boolean };

/** Loads the built-in geometry a map spec needs. `geometry` null means the chart is not a map. `retry` tries again after a failed load. */
export function useGeo(geometry: Geometry | null): { geo: GeoIndex | null; loading: boolean; failed: boolean; retry: () => void } {
  const [state, setState] = useState<Loaded | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (geometry === null) return;
    let cancelled = false;
    loadGeo(geometry).then(
      (geo) => !cancelled && setState({ geometry, geo, failed: false }),
      () => !cancelled && setState({ geometry, geo: null, failed: true }),
    );
    return () => {
      cancelled = true;
    };
  }, [geometry, attempt]);

  const retry = useCallback(() => {
    setState(null);
    setAttempt((n) => n + 1);
  }, []);

  const current = state && state.geometry === geometry ? state : null;
  return { geo: current?.geo ?? null, loading: geometry !== null && current === null, failed: current?.failed ?? false, retry };
}
