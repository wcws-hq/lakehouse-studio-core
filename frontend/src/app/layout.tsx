// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Metadata } from "next";
import "./globals.css";
import { Suspense } from "react";
import Sidebar from "@/components/Sidebar";
import AuthGate from "@/components/auth/AuthGate";
import TopBar from "@/components/shell/TopBar";
import { Toaster } from "@/components/shell/Toaster";
import DiagnosticsProvider from "@/components/diagnostics/DiagnosticsProvider";
import { siteUrl } from "@/lib/site";

export const metadata: Metadata = { title: "Lakehouse Studio", metadataBase: new URL(siteUrl()) };

/**
 * Resolves the saved theme (localStorage "ls-theme": oled | dark | light | system, default oled; system follows the OS between light and oled)
 * and the table density ("ls-density": comfortable | dense) before first paint, so there is no flash. Keep in step with components/admin/prefs.ts.
 */
const THEME_SCRIPT = `(function(){var d=document.documentElement;try{var t=localStorage.getItem("ls-theme");if(t!=="dark"&&t!=="light"&&t!=="system")t="oled";if(t==="system")t=matchMedia("(prefers-color-scheme: light)").matches?"light":"oled";d.dataset.theme=t;if(localStorage.getItem("ls-density")==="dense")d.dataset.density="dense"}catch(e){d.dataset.theme="oled"}})()`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" data-theme="oled" suppressHydrationWarning>
      <head><script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} /></head>
      <body className="flex h-screen flex-col overflow-hidden">
        <Suspense fallback={null}><DiagnosticsProvider /></Suspense>
        <Suspense fallback={null}>
          <AuthGate header={<Suspense fallback={null}><TopBar /></Suspense>} sidebar={<Suspense fallback={null}><Sidebar /></Suspense>}>{children}</AuthGate>
        </Suspense>
        <Toaster />
      </body>
    </html>
  );
}
