import type { NextConfig } from "next";

const dev = process.env.NODE_ENV === "development";
// The browser talks to the API directly (see src/app/lib.ts), so it is the one cross-origin place the pages may connect to and embed.
const apiOrigin = new URL(process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").origin;
const apiSocket = apiOrigin.replace(/^http/, "ws");

/**
 * Nonce-less policy: every route stays statically renderable. These 'unsafe-' sources are there on purpose:
 *  - script-src 'unsafe-inline': Next's bootstrap and flight-data scripts and the theme script in layout.tsx are inline, and cell outputs
 *    rendered in a sandboxed srcdoc iframe inherit this policy, so their inline script runs under it too.
 *  - script-src 'unsafe-eval' (development only): React and the dev bundler use eval for debug info; production code never does.
 *  - style-src 'unsafe-inline': Monaco injects <style> elements and React renders style attributes throughout the UI.
 * Monaco's language workers are created from blob: URLs (worker-src); its icon font is bundled (font-src 'self', data: for inlined assets).
 * img-src allows https: because dashboard image widgets and Markdown show images from any address the author enters; the API origin serves
 * artifact previews. Hosted apps are previewed in an iframe of the API origin (frame-src).
 * form-action allows https: because SAML single logout with the POST binding auto-submits a form to the identity provider (AuthGate.sendIdpLogout),
 * and the provider's address is whatever the administrator configured; plain http: only in development, for a local test provider.
 */
const directives = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${dev ? " 'unsafe-eval'" : ""}`,
  "style-src 'self' 'unsafe-inline'",
  `img-src 'self' data: blob: https: ${apiOrigin}`,
  "font-src 'self' data:",
  `connect-src 'self' ${apiOrigin} ${apiSocket}${dev ? " http://localhost:* ws://localhost:*" : ""}`,
  "worker-src 'self' blob:",
  `frame-src ${apiOrigin}`,
  "object-src 'none'",
  "base-uri 'self'",
  `form-action 'self' https:${dev ? " http:" : ""}`,
];

const common = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=(), payment=()" },
  // Sign-in is a full-page redirect (OIDC, SAML), never a popup, so the page can live in its own browsing context group.
  { key: "Cross-Origin-Opener-Policy", value: "same-origin" },
  ...(dev ? [] : [{ key: "Strict-Transport-Security", value: "max-age=31536000" }]),
];

// A published dashboard offers an "Embed dashboard" snippet that frames the chromeless /embed/dashboards/<id> page, so that one page may be framed by any site; everything else may not be framed at all.
const EMBEDDABLE_PATH = "/embed/dashboards/:id";
const NOT_EMBEDDABLE = "/((?!embed/dashboards/[^/]+$).*)"; // path-to-regexp: the regex lives inside the group

const nextConfig: NextConfig = {
  // Parallel dev servers of one checkout (isolated test stacks) each need their own output and lock; unset means the default `.next`.
  distDir: process.env.NEXT_DIST_DIR || ".next",
  typescript: { tsconfigPath: process.env.NEXT_DIST_DIR === ".next-public-site-check" ? "tsconfig.public-site.json" : "tsconfig.json" },
  cacheComponents: true,
  partialPrefetching: true,
  experimental: { instantInsights: { validationLevel: "manual-warning" } },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async headers() {
    return [
      { source: NOT_EMBEDDABLE, headers: [...common, { key: "X-Frame-Options", value: "DENY" }, { key: "Content-Security-Policy", value: [...directives, "frame-ancestors 'none'"].join("; ") }] },
      { source: EMBEDDABLE_PATH, headers: [...common, { key: "Content-Security-Policy", value: [...directives, "frame-ancestors *"].join("; ") }] },
    ];
  },
};

export default nextConfig;
