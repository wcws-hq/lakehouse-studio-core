// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { ImageResponse } from "next/og";

export const alt = "Forewarden presents Lakehouse Studio: Your Data. On Your Terms. On Your Premises.";
export const size = { width: 1200, height: 630 };
export const contentType = "image/png";

/**
 * The share card, drawn at build time with next/og and its bundled font, so it needs no network and no font files. The colors are literal because an
 * image cannot read the page's CSS tokens; they are the OLED palette of globals.css (--bg, --text, --muted, --accent, --accent-2, --accent-3).
 */
export default function OpenGraphImage() {
  return new ImageResponse(
    (
      <div style={{ width: "100%", height: "100%", display: "flex", flexDirection: "column", justifyContent: "space-between", padding: 72, background: "#000000", backgroundImage: "radial-gradient(circle at 78% 0%, rgba(79,157,255,0.38), rgba(0,0,0,0) 55%), radial-gradient(circle at 0% 0%, rgba(167,139,250,0.2), rgba(0,0,0,0) 45%)", color: "#f5f7fb" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 20 }}>
          <div style={{ width: 56, height: 56, borderRadius: 16, display: "flex", background: "linear-gradient(135deg, #22d3ee, #4f9dff 55%, #a78bfa)" }} />
          <div style={{ display: "flex", fontSize: 36, fontWeight: 700 }}>Forewarden</div>
          <div style={{ display: "flex", fontSize: 28, color: "#a1abbb" }}>Lakehouse Studio</div>
        </div>
        <div style={{ display: "flex", flexDirection: "column", fontSize: 92, fontWeight: 700, lineHeight: 1.04, letterSpacing: -3 }}>
          <div style={{ display: "flex" }}>Your Data.</div>
          <div style={{ display: "flex", color: "#4f9dff" }}>On Your Terms.</div>
          <div style={{ display: "flex" }}>On Your Premises.</div>
        </div>
        <div style={{ display: "flex", fontSize: 30, color: "#a1abbb" }}>SQL, notebooks, dbt, jobs, dashboards and Vyx, on your own servers.</div>
      </div>
    ),
    size,
  );
}
