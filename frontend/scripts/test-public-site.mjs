// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * End to end check of LAKEHOUSE_PUBLIC_SITE against a production build, without touching the dev build or any running server. Dependency free.
 * Run from the repository root with Node 22:
 *
 *   node frontend/scripts/test-public-site.mjs
 *
 * It builds once into its own output directory (frontend/.next-public-site-check, NEXT_DIST_DIR) with NEXT_PUBLIC_API_URL=http://127.0.0.1:1, then starts
 * `next start` on a free port twice from that SAME build, once with LAKEHOUSE_PUBLIC_SITE unset (default), once with `off`, plus ` Off ` (case and padding) and
 * `nonsense` (means on). It proves the switch is read at run time: no rebuild between the starts. Sign-in is on (LAKEHOUSE_AUTH=enabled). The directory is
 * removed at the end, unless `--keep` is given (then the next run reuses it and skips the build). Exits 0 when every assertion holds.
 */
import { spawn, spawnSync } from "node:child_process";
import { existsSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { fileURLToPath } from "node:url";
import path from "node:path";

const FRONTEND = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const DIST = ".next-public-site-check";
const keep = process.argv.includes("--keep");
const failures = [];
let passed = 0;

function check(name, ok, detail = "") {
  if (ok) { passed++; console.log(`ok    ${name}`); } else { failures.push(name); console.log(`FAIL  ${name}  [${String(detail).slice(0, 300)}]`); }
}

function freePort() {
  return new Promise((resolve, reject) => {
    const s = createServer();
    s.listen(0, "127.0.0.1", () => { const { port } = s.address(); s.close(() => resolve(port)); });
    s.on("error", reject);
  });
}

const baseEnv = () => {
  const env = { ...process.env, NEXT_DIST_DIR: DIST, NEXT_PUBLIC_API_URL: "http://127.0.0.1:1", LAKEHOUSE_AUTH: "enabled", NEXT_TELEMETRY_DISABLED: "1" };
  delete env.LAKEHOUSE_PUBLIC_SITE;
  delete env.NEXT_PUBLIC_SITE_URL;
  delete env.LAKEHOUSE_PUBLIC_URL;
  delete env.NODE_ENV;
  return env;
};

async function serve(site) {
  const port = await freePort();
  const env = baseEnv();
  if (site !== undefined) env.LAKEHOUSE_PUBLIC_SITE = site;
  const proc = spawn("pnpm", ["exec", "next", "start", "-H", "127.0.0.1", "-p", String(port)], { cwd: FRONTEND, env, stdio: ["ignore", "pipe", "pipe"], detached: true });
  let log = "";
  proc.stdout.on("data", (d) => { log += d; });
  proc.stderr.on("data", (d) => { log += d; });
  const base = `http://127.0.0.1:${port}`;
  for (let i = 0; i < 120; i++) {
    try { await fetch(`${base}/robots.txt`, { redirect: "manual" }); break; } catch { await new Promise((r) => setTimeout(r, 500)); }
    if (i === 119) throw new Error(`next start did not come up:\n${log}`);
  }
  return { base, stop: () => { try { process.kill(-proc.pid, "SIGTERM"); } catch { /* already gone */ } } };
}

const get = async (base, p, headers = {}) => {
  const r = await fetch(base + p, { redirect: "manual", headers }); // no cookie: a signed-out visitor
  return { status: r.status, location: r.headers.get("location"), cache: r.headers.get("cache-control"), type: r.headers.get("content-type") ?? "", text: await r.text() };
};

const LANDING = /Forewarden/;

async function scenario(label, site, expectOff) {
  console.log(`\n--- LAKEHOUSE_PUBLIC_SITE=${site === undefined ? "(unset)" : JSON.stringify(site)}`);
  const s = await serve(site);
  try {
    const home = await get(s.base, "/");
    const fw = await get(s.base, "/forewarden");
    const og = await get(s.base, "/forewarden/opengraph-image");
    const robots = await get(s.base, "/robots.txt");
    const map = await get(s.base, "/sitemap.xml");
    const notice = await get(s.base, "/logging-notice");
    const login = await get(s.base, "/login");
    if (expectOff) {
      check(`${label}: / signed out redirects to /login`, home.status === 307 && /^(http:\/\/127\.0\.0\.1:\d+)?\/login$/.test(home.location ?? ""), `${home.status} ${home.location}`);
      const proxied = await get(s.base, "/", { "x-forwarded-host": "lake.example.com", "x-forwarded-proto": "https" });
      check(`${label}: behind a reverse proxy the redirect keeps the public host`, proxied.status === 307 && proxied.location === "https://lake.example.com/login", `${proxied.status} ${proxied.location}`);
      check(`${label}: / is not the landing page`, !LANDING.test(home.text), home.text.slice(0, 100));
      check(`${label}: / keeps Cache-Control private`, /private/.test(home.cache ?? ""), home.cache);
      check(`${label}: /forewarden is 404`, fw.status === 404 && !/Join the waitlist|id="request-access"/.test(fw.text), String(fw.status));
      check(`${label}: /forewarden share image is 404`, og.status === 404, String(og.status));
      check(`${label}: robots.txt disallows everything`, robots.status === 200 && robots.type.startsWith("text/plain") && robots.text === "User-agent: *\nDisallow: /\n", JSON.stringify(robots.text));
      check(`${label}: sitemap.xml is 404`, map.status === 404, String(map.status));
    } else {
      check(`${label}: / signed out shows the landing page (rewrite, 200)`, home.status === 200 && /id="request-access"/.test(home.text), `${home.status}`);
      check(`${label}: /forewarden is 200`, fw.status === 200 && /id="request-access"/.test(fw.text), String(fw.status));
      check(`${label}: local canonical and share image resolve to the web app, not the API`,
        /rel="canonical" href="http:\/\/localhost:3000\/?"/.test(home.text) &&
        /property="og:image" content="http:\/\/localhost:3000\/forewarden\/opengraph-image/.test(home.text) &&
        map.text.includes("<loc>http://localhost:3000/</loc>"));
      check(`${label}: robots.txt allows the landing page and names the sitemap`, robots.status === 200 && /Allow: \/\$/.test(robots.text) && /Sitemap: /.test(robots.text), robots.text);
      check(`${label}: sitemap.xml is 200`, map.status === 200 && /<urlset/.test(map.text), String(map.status));
    }
    check(`${label}: /logging-notice is 200`, notice.status === 200, String(notice.status));
    check(`${label}: /login is 200`, login.status === 200, String(login.status));
  } finally {
    s.stop();
  }
}

if (!keep || !existsSync(path.join(FRONTEND, DIST, "BUILD_ID"))) {
  // Next writes a reference to its route declarations even with a separate tsconfig.
  const types = path.join(FRONTEND, "next-env.d.ts");
  const previous = existsSync(types) ? readFileSync(types) : null;
  try {
    const r = spawnSync("pnpm", ["exec", "next", "build"], { cwd: FRONTEND, env: baseEnv(), stdio: "inherit" });
    if (r.status !== 0) throw new Error("Public site build failed");
  } finally {
    if (previous) writeFileSync(types, previous);
    else rmSync(types, { force: true });
  }
}
try {
  await scenario("default", undefined, false);
  await scenario("on", "on", false);
  await scenario("off", "off", true);
  await scenario("Off padded", " Off ", true);
  await scenario("invalid means on", "nonsense", false);
} finally {
  if (!keep) rmSync(path.join(FRONTEND, DIST), { recursive: true, force: true });
}
console.log(`\n${passed} checks passed${failures.length ? `, ${failures.length} FAILED: ${failures.join("; ")}` : ""}`);
process.exit(failures.length ? 1 : 0);
