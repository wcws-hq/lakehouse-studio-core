// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useContext, useMemo, type CSSProperties } from "react";
import { API } from "@/app/lib";
import { AuthContext, type Branding } from "./session";

export const DEFAULT_PRODUCT_NAME = "Lakehouse Studio";

const FALLBACK: Branding = { product_name: DEFAULT_PRODUCT_NAME, org_name: "", accent: null, welcome: "", terms_url: "", privacy_url: "", support_contact: "", logo_url: null };

/** The account's sign-in branding with the logo resolved to a URL the browser can load. Safe outside the AuthGate (error pages): it then returns the built-in look. */
export function useBranding(): Branding & { logoSrc: string | null } {
  const branding = useContext(AuthContext)?.status.branding ?? FALLBACK;
  return useMemo(() => {
    const logo = branding.logo_url;
    return { ...branding, product_name: branding.product_name || DEFAULT_PRODUCT_NAME, logoSrc: logo ? (logo.startsWith("/") ? `${API}${logo}` : logo) : null };
  }, [branding]);
}

/** Only an http(s) link is rendered as a link (terms and privacy URLs come from the account settings). */
export function webUrl(value: string): string | null {
  return /^https?:\/\//i.test(value.trim()) ? value.trim() : null;
}

/** Relative luminance of "#rrggbb" (WCAG), 0 to 1. */
function luminance(hex: string): number {
  const channel = (i: number) => {
    const c = parseInt(hex.slice(1 + i * 2, 3 + i * 2), 16) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * channel(0) + 0.7152 * channel(1) + 0.0722 * channel(2);
}

/** The account's accent when it is a valid "#rrggbb", else null (the theme's own accent applies). */
function brandAccent(accent: string | null): string | null {
  return accent && /^#[0-9a-f]{6}$/i.test(accent) ? accent : null;
}

/**
 * Inline custom properties that carry the account's accent into a sign-in scope (see `.ls-auth-scope` in globals.css): the aurora tint and the
 * primary button gradient. A light accent gets dark button text, a dark one white text, so the label stays readable on any brand color.
 * Without a valid "#rrggbb" accent the theme's own colors apply.
 */
export function brandStyle(accent: string | null): CSSProperties {
  const hex = brandAccent(accent);
  if (!hex) return {};
  const lightAccent = luminance(hex) > 0.22;
  const grad = lightAccent
    ? "linear-gradient(135deg, color-mix(in srgb, var(--brand-accent) 78%, white) 0%, var(--brand-accent) 100%)"
    : "linear-gradient(135deg, var(--brand-accent) 0%, color-mix(in srgb, var(--brand-accent) 74%, black) 100%)";
  return {
    "--brand-accent": hex,
    "--ls-auth-grad": grad,
    "--ls-auth-on": lightAccent ? "var(--accent-fg)" : "var(--on-grad)",
    "--ls-auth-c2": "color-mix(in srgb, var(--brand-accent) 55%, var(--accent-2))",
    "--ls-auth-c3": "color-mix(in srgb, var(--brand-accent) 60%, var(--accent-3))",
  } as CSSProperties;
}
