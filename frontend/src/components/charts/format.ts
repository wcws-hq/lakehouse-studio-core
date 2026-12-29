// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

const UNITS: [number, string][] = [[1e3, "K"], [1e6, "M"], [1e9, "B"], [1e12, "T"]];

/** Two significant digits for values too small for two decimals (a learning rate of 0.0012 is not "0"); scientific below 1e-4. */
function smallNumber(n: number): string {
  return Math.abs(n) < 1e-4 ? n.toExponential(1).replace(".0e", "e") : String(Number(n.toPrecision(2)));
}

/** Compact notation: 1.2K, 3.4M, 5.6B, 7.8T. Values under 1000 keep up to 2 decimals, tiny values keep two significant digits. */
export function compactNumber(n: number): string {
  if (!Number.isFinite(n)) return String(n);
  const abs = Math.abs(n);
  const scale = (i: number) => {
    const scaled = n / UNITS[i][0];
    return Number(scaled.toFixed(Math.abs(scaled) >= 100 ? 0 : Math.abs(scaled) >= 10 ? 1 : 2));
  };
  let unit = -1;
  UNITS.forEach(([size], i) => { if (abs >= size) unit = i; });
  if (unit >= 0) {
    let value = scale(unit);
    if (Math.abs(value) >= 1000 && unit < UNITS.length - 1) value = scale(++unit); // 999,999 is 1M, not 1000K
    return `${value}${UNITS[unit][1]}`;
  }
  return abs !== 0 && abs < 0.1 ? smallNumber(n) : String(Number(n.toFixed(2)));
}

/** Full precision for tooltips: thousands separators, up to 3 decimals, three significant digits below 0.01. */
export function exactNumber(n: number): string {
  if (!Number.isFinite(n)) return String(n);
  if (Number.isInteger(n)) return n.toLocaleString("en-US");
  const abs = Math.abs(n);
  if (abs < 1e-6) return n.toExponential(2).replace(/\.?0+e/, "e");
  return n.toLocaleString("en-US", abs < 0.01 ? { maximumSignificantDigits: 3 } : { maximumFractionDigits: 3 });
}

export function escapeHtml(s: string): string {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

export function truncateLabel(s: string, max: number): string {
  return s.length > max ? `${s.slice(0, max - 1)}\u2026` : s;
}
