// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Viewport } from "next";
import "@/components/public/landing.css";
import CursorGlow from "@/components/public/CursorGlow";

// The page is always black, whatever theme the visitor stored, so the browser chrome and form controls follow it.
export const viewport: Viewport = { themeColor: "#000000", colorScheme: "dark" };

/**
 * Shell of the public site, which lives outside the signed-in app: no top bar, no sidebar, no session. The root layout's body is a fixed-height column that
 * does not scroll, so this element is the scroll container (the page below it sticks its navigation to it). `data-chart-surface="dark"` re-declares the OLED
 * design tokens for this subtree (globals.css), so the stored theme (light, soft dark, system) never changes how the page looks and the root theme script
 * and the app's theme handling stay untouched.
 */
export default function PublicLayout({ children }: { children: React.ReactNode }) {
  return (
    <div data-chart-surface="dark" className="fw-root h-full min-h-0 flex-1 overflow-y-auto overflow-x-hidden">
      <a href="#main" className="fw-skip">Skip to content</a>
      <CursorGlow />
      {children}
    </div>
  );
}
