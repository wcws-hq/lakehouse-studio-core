// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect } from "react";
import { usePathname } from "next/navigation";
import { API } from "@/app/lib";
import { diag } from "@/lib/diagnostics";

/**
 * Starts diagnostics capture once for every page, public and signed in (mounted in the root layout). Renders nothing.
 * It follows route changes; whether a person is signed in comes from the AuthGate (`diag.setAuthenticated`), which switches
 * between full capture and crash-only capture without a reload. What is collected: see /logging-notice.
 */
export default function DiagnosticsProvider() {
  const path = usePathname();
  useEffect(() => {
    diag.start(API);
    return () => diag.stop();
  }, []);
  useEffect(() => { diag.navigate(path); }, [path]);
  return null;
}
