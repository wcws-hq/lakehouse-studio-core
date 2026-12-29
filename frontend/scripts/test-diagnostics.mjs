// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Unit tests for the client-side scrubbing and route templating of the diagnostics system.
 * Run from the repository root with plain Node 22 (no build, no dependencies):
 *
 *   node --experimental-strip-types frontend/scripts/test-diagnostics.mjs
 *
 * Exits 0 when every assertion holds, 1 otherwise, and prints a summary either way.
 */
import { MAX_MESSAGE, scrub, trimStack } from "../src/lib/diagnostics/scrub.ts";
import { createPollFilter } from "../src/lib/diagnostics/polling.ts";
import { apiRouteTemplate, routeTemplate } from "../src/lib/diagnostics/route.ts";

let passed = 0;
const failures = [];

function check(name, ok, detail) {
  if (ok) { passed++; return; }
  failures.push(detail === undefined ? name : `${name}: ${detail}`);
}
const eq = (name, actual, expected) => check(name, actual === expected, `got ${JSON.stringify(actual)}, want ${JSON.stringify(expected)}`);
/** The secret must be gone and scrubbing must be stable. */
function gone(name, input, ...secrets) {
  const out = scrub(input);
  for (const s of secrets) check(`${name} (${s.slice(0, 18)})`, !out.includes(s), `still in ${JSON.stringify(out)}`);
  eq(`${name} idempotent`, scrub(out), out);
  return out;
}

const JWT = ["eyJ" + "A".repeat(24), "eyJ" + "B".repeat(24), "sample_signature"].join(".");
const HEX = "9f2c4a7be81d4c3a9b05d6e7f8a1b2c3";
const OPAQUE = "dGhpcyBpcyBhIHNlY3JldCB0b2tlbiB2YWx1ZQ9876xyz";

// --- scrub: single patterns
gone("email", "Failed for alice.smith+test@example.co.uk today", "alice.smith", "example.co.uk");
eq("email placeholder", scrub("mail bob@corp.io now"), "mail [email] now");
gone("jwt", `Authorization failed with ${JWT}`, JWT, "eyJhbGci");
gone("jwt bare", "got eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9 in the url", "eyJhbGci");
gone("lks token", "token lks_9aF3kQ2xLmN8pR4sTuVw used", "lks_9aF3kQ2xLmN8pR4sTuVw", "9aF3kQ2xLmN8pR4sTuVw");
gone("bearer", "header Bearer abc123.def-456_ghi/jkl=", "abc123.def-456_ghi");
eq("bearer placeholder", scrub("Bearer abc123def"), "Bearer [token]");
gone("hex", `trace ${HEX} failed`, HEX);
gone("hex 24", "id 0123456789abcdef01234567 bad", "0123456789abcdef01234567");
gone("base64ish", `blob ${OPAQUE} end`, OPAQUE);
gone("url-safe token", "key Zm9vYmFyMTIzNDU2Nzg5MGFiY2RlZmdoaWprbG1ub3A- end", "Zm9vYmFyMTIzNDU2Nzg5MGFiY2RlZmdoaWprbG1ub3A");
gone("all letters mixed", "token AbCdEfGhIjKlMnOpQrStUvWxYzAbCdEfGhIjKlMn here", "AbCdEfGhIjKlMnOpQrStUvWxYzAbCdEfGhIjKlMn");
gone("password=", "login password=hunter2 ok", "hunter2");
gone("password json", '{"user":"a","password":"correct horse"}', "correct horse");
gone("passwd colon", "passwd: s3cr3t!", "s3cr3t");
gone("secret", "client_secret=abcDEF12 and next", "abcDEF12");
const sampleKey = "test_" + "x".repeat(12);
gone("api_key", `api_key=${sampleKey} more`, sampleKey);
gone("apikey header", "x-apikey: 55aa66bb7", "55aa66bb7");
gone("token pair", "access_token=zzz111 refresh", "zzz111");
gone("cookie header", "Cookie: session=abc123; theme=dark; other=1\nnext line", "abc123", "theme=dark");
check("cookie keeps next line", scrub("Cookie: session=abc\nnext line").includes("next line"));
gone("authorization header", "Authorization: Basic dXNlcjpwYXNzd29yZA==", "dXNlcjpwYXNzd29yZA");
gone("set-cookie", "Set-Cookie: id=a1b2c3; Path=/; HttpOnly", "a1b2c3");
gone("card spaces", "paid with 4111 1111 1111 1111 yesterday", "4111 1111 1111 1111", "4111");
gone("card dashes", "card 5500-0000-0000-0004.", "5500-0000-0000-0004");
gone("card plain", "card 4242424242424242", "4242424242424242");
eq("short numbers stay", scrub("ran 12 jobs in 340 ms on 2026-10-16"), "ran 12 jobs in 340 ms on 2026-10-16");
eq("plain text stays", scrub("TypeError: Cannot read properties of undefined (reading 'name')"), "TypeError: Cannot read properties of undefined (reading 'name')");
eq("camelCase stays", scrub("createDashboardWidgetInstanceFromTemplateConfig is not a function"), "createDashboardWidgetInstanceFromTemplateConfig is not a function");
eq("kebab words stay", scrub("slug this-is-a-very-long-descriptive-kebab-name-without-digits end"), "slug this-is-a-very-long-descriptive-kebab-name-without-digits end");

// --- scrub: URLs
const sampleFragment = "fake".repeat(4);
const fragment = gone("fragment", `open https://app.example.com/jobs/5#access_token=${sampleFragment}`, sampleFragment, "#");
eq("fragment url", fragment, "open https://app.example.com/jobs/5");
const query = gone("query tokens", "GET https://api.example.com/api/x?token=tok123&code=abc&tab=sql&page=2&sort=name&secret=1", "tok123", "code=abc", "secret=1");
check("query allow-list kept", query.includes("tab=sql") && query.includes("page=2") && query.includes("sort=name"), query);
check("query others masked", query.includes("token=[x]") && query.includes("code=[x]"), query);
eq("custom allow-list", scrub("https://h/p?code=abc&tab=x", MAX_MESSAGE, ["code"]), "https://h/p?code=abc&tab=[x]");
eq("default allow-list is tab, page, sort, view", scrub("https://h/p?view=a&sort=b&page=1&tab=c&other=d"), "https://h/p?view=a&sort=b&page=1&tab=c&other=[x]");
gone("userinfo", "clone https://bob:pw123@git.example.com/repo.git failed", "bob", "pw123");
eq("userinfo url", scrub("https://bob:pw123@git.example.com/repo.git"), "https://git.example.com/repo.git");
gone("relative query", "failed /api/jobs?api_key=abc999&x=1 again", "abc999");
eq("relative fragment", scrub("see /docs/page#secret-section now"), "see /docs/page now");
eq("path without query kept", scrub("at /Users/dev/app/src/file.ts"), "at /Users/dev/app/src/file.ts");
eq("trailing punctuation", scrub("see https://h.io/a?tab=1."), "see https://h.io/a?tab=1.");
check("bare query value dropped", !scrub("https://h/p?justatoken&x=1").includes("justatoken"));

// --- scrub: nested combos
const combo = gone(
  "combo",
  `POST https://u:p@api.example.com/login?token=zz9&tab=a#frag failed for carol@example.com with Bearer ${HEX} jwt ${JWT} card 4111-1111-1111-1111 password=hunter2 lks_abcDEF123456xyz`,
  "carol", "zz9", "frag", "hunter2", "4111", "lks_abc", HEX, "eyJhbGci", "u:p@",
);
check("combo keeps allow-listed", combo.includes("tab=a"), combo);
gone("nested placeholders", "[email] Bearer [token] password=[x] [jwt] [card] [hex]", "@");
eq("placeholder stable", scrub("[email] Bearer [token] password=[x]"), "[email] Bearer [token] password=[x]");

// --- scrub: idempotence on a corpus
const corpus = [
  "", " ", "a", "Bearer", "password=", "password=[", "https://", "https://a?b", "?tab=1&", "eyJ", "lks_", "a@b", "a@b.c",
  JWT + JWT, `${HEX}${HEX}`, "x".repeat(40), "A1".repeat(40), "https://h/p?a=1&a=2&a=3#" + "z".repeat(50),
  "Cookie: " + "a=b; ".repeat(100), "password=" + "q".repeat(5000), "\uD83D\uDE00 ok \uD83D", "5".repeat(30), "4111 1111 1111 1111 ".repeat(30),
  "tok=" + "9f2c".repeat(200), "{" + '"password":"x",'.repeat(200) + "}", "https://h/?" + "k=v&".repeat(100),
];
for (const text of corpus) {
  const out = scrub(text);
  eq(`idempotent ${JSON.stringify(text.slice(0, 24))}`, scrub(out), out);
  check(`cap ${JSON.stringify(text.slice(0, 24))}`, out.length <= MAX_MESSAGE);
}
for (const max of [1, 2, 3, 10, 37, 120]) {
  for (const text of ["password=hunter2 and https://h/p?token=abc#x email a@b.co", "Bearer abcdefghijklmnop", "x".repeat(300), JWT]) {
    const out = scrub(text, max);
    check(`cap ${max}`, out.length <= max, `${out.length} > ${max}`);
    eq(`idempotent at cap ${max}`, scrub(out, max), out);
  }
}

// --- scrub: surrogates, caps, non-strings
check("lone high surrogate replaced", !/[\uD800-\uDBFF](?![\uDC00-\uDFFF])/.test(scrub("a\uD83Db")));
check("lone low surrogate replaced", !/(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(scrub("a\uDE00b")));
eq("valid pair kept", scrub("ok \uD83D\uDE00"), "ok \uD83D\uDE00");
eq("control characters removed", scrub("a\u0000b\u0007c\td"), "abc\td");
eq("message cap", scrub("a b ".repeat(1000)).length, MAX_MESSAGE);
check("cap ends with ellipsis", scrub("a b ".repeat(1000)).endsWith("\u2026"));
eq("explicit cap", scrub("hello world, this is long", 10), "hello wor\u2026");
eq("non-string", scrub(undefined), "");
eq("number", scrub(42), "");
check("cut never splits an emoji", !/[\uD800-\uDBFF]$/.test(scrub("\uD83D\uDE00".repeat(2000))));

// --- scrub: stack trimming
const stack = [
  "TypeError: x is not a function",
  "    at render (https://studio.example.org/_next/static/chunks/app/page.js?v=abc123token:10:20)",
  "    at https://studio.example.org/_next/static/chunks/main.js#frag:5:6",
  "    at inject (chrome-extension://abcdefghijklmnop/content.js:1:2)",
  "    at async run (webpack-internal:///(app-pages-browser)/./src/app/page.tsx:42:7)",
  "gecko@https://h.io/a/b.js?x=1:3:4",
  "    at blob (blob:https://h.io/1234-5678:1:1)",
].join("\n");
const trimmed = trimStack(stack) ?? "";
check("stack keeps path function line col", trimmed.includes("at render (/_next/static/chunks/app/page.js:10:20)"), trimmed);
check("stack drops origin", !trimmed.includes("studio.example.org") && !trimmed.includes("h.io"), trimmed);
check("stack drops query and hash", !trimmed.includes("abc123token") && !trimmed.includes("frag"), trimmed);
check("stack drops extension frames", !trimmed.includes("chrome-extension") && !trimmed.includes("content.js"), trimmed);
check("stack keeps webpack frame", trimmed.includes("src/app/page.tsx:42:7"), trimmed);
check("stack keeps gecko frame", trimmed.includes("at gecko (/a/b.js:3:4)"), trimmed);
check("stack blob frame anonymous", trimmed.includes("<anonymous>"), trimmed);
check("stack first line kept", trimmed.startsWith("TypeError: x is not a function"), trimmed);
check("stack cap", (trimStack("at f (/a.js:1:1)\n".repeat(5000)) ?? "").length <= 4000);
check("stack message scrubbed", !(trimStack("Error: bad for bob@x.io\n    at f (/a.js:1:1)") ?? "").includes("bob@"));
eq("empty stack", trimStack("  "), null);
eq("non-string stack", trimStack(undefined), null);

// --- bounded time
for (const [name, text] of [
  ["a-run", "a".repeat(2_000_000)],
  ["token-run", "token".repeat(200_000)],
  ["at-run", "a@".repeat(500_000)],
  ["digit-run", "1 ".repeat(1_000_000)],
  ["url-run", "https://" + "a/".repeat(500_000) + "?" + "k=v&".repeat(100_000)],
  ["password-run", "password=".repeat(200_000)],
  ["dash-run", "-".repeat(2_000_000)],
]) {
  const t = Date.now();
  const out = scrub(text);
  const ms = Date.now() - t;
  check(`bounded time ${name}`, ms < 1500 && out.length <= MAX_MESSAGE, `${ms} ms, ${out.length} chars`);
  const s = Date.now();
  trimStack(text);
  check(`bounded stack ${name}`, Date.now() - s < 1500, `${Date.now() - s} ms`);
}

// --- routeTemplate
eq("route numeric", routeTemplate("/jobs/123/runs/9"), "/jobs/:id/runs/:id");
eq("route uuid", routeTemplate("/jobs/3f2a9c1e-8b7d-4e6f-9a0b-1c2d3e4f5a6b"), "/jobs/:id");
eq("route hex", routeTemplate("/jobs/123/runs/9f2c4a7be81d"), "/jobs/:id/runs/:id");
eq("route short hex word stays", routeTemplate("/jobs/runs/cafe"), "/jobs/runs/cafe");
eq("route email", routeTemplate("/settings/users/alice@example.com"), "/settings/users/:id");
eq("route encoded email", routeTemplate("/settings/users/alice%40example.com"), "/settings/users/:id");
eq("route long token", routeTemplate("/share/dGhpcyBpcyBhIHNlY3JldCB0b2tlbiB2YWx1ZQ"), "/share/:id");
eq("route base64ish with digits", routeTemplate("/s/Ab12Cd34Ef56Gh78Ij90"), "/s/:id");
eq("route very long segment", routeTemplate(`/x/${"a".repeat(60)}`), "/x/:id");
eq("route version", routeTemplate("/api/1.2.3/x"), "/api/:id/x");
eq("route query and fragment dropped", routeTemplate("/sql/editor?tab=1&token=abc#frag"), "/sql/editor");
eq("route absolute url", routeTemplate("https://studio.example.org/jobs/12?x=1"), "/jobs/:id");
eq("route root", routeTemplate("/"), "/");
eq("route empty", routeTemplate(""), "/");
eq("route non-string", routeTemplate(undefined), "/");
eq("route no leading slash", routeTemplate("jobs/5"), "/jobs/:id");
eq("route names stay", routeTemplate("/catalog/main/sales/orders"), "/catalog/main/sales/orders");
eq("route double slash", routeTemplate("//jobs///5/"), "/jobs/:id");
eq("route depth cap", routeTemplate("/a/b/c/d/e/f/g/h/i/j"), "/a/b/c/d/e/f/g/h/*");
check("route length cap", routeTemplate("/" + Array.from({ length: 8 }, () => "abcdefghijklmnopqrstu").join("/")).length <= 120);
check("route weird chars harmless", !/[<>"\s]/.test(routeTemplate("/a b/<script>/\"x\"")));
for (const p of ["/jobs/123/runs/9f2c4a7be81d", "/a/b/c/d/e/f/g/h/i/j", "/x/" + "ab".repeat(200), "/settings/users/a@b.co", "/s/Ab12Cd34Ef56Gh78Ij90", "/"]) {
  eq(`route idempotent ${p.slice(0, 20)}`, routeTemplate(routeTemplate(p)), routeTemplate(p));
}
check("route bounded time", (() => { const t = Date.now(); routeTemplate("/a".repeat(1_000_000)); return Date.now() - t < 500; })());

// --- apiRouteTemplate
eq("api route", apiRouteTemplate("/api/jobs/12?x=1"), "/api/jobs/:id");
eq("api absolute", apiRouteTemplate("http://localhost:8000/api/jobs/12/runs/3f2a9c1e-8b7d-4e6f-9a0b-1c2d3e4f5a6b?x=1"), "/api/jobs/:id/runs/:id");
eq("api depth", apiRouteTemplate("/api/a/b/c/d/e/f/g/h/i/j/k"), "/api/a/b/c/d/e/f/g/h/i/*");
eq("api idempotent", apiRouteTemplate(apiRouteTemplate("/api/jobs/12")), "/api/jobs/:id");

// --- background polling does not crowd the breadcrumb window
{
  const record = createPollFilter(300_000);
  const t0 = 1_000_000;
  eq("poll: first GET is recorded", record("GET", "/api/notifications/unread-count", 200, t0), true);
  eq("poll: the same GET 30 s later is not", record("GET", "/api/notifications/unread-count", 200, t0 + 30_000), false);
  eq("poll: a different route is recorded", record("GET", "/api/notifications/toast-prefs", 200, t0 + 31_000), true);
  eq("poll: ... and its repeat is not", record("GET", "/api/notifications/toast-prefs", 304, t0 + 90_000), false);
  eq("poll: after 5 minutes it is recorded again", record("GET", "/api/notifications/unread-count", 200, t0 + 300_001), true);
  eq("poll: a failed GET is always recorded", record("GET", "/api/notifications/unread-count", 500, t0 + 300_002), true);
  eq("poll: ... also a repeat of it", record("GET", "/api/notifications/unread-count", 503, t0 + 300_003), true);
  eq("poll: a GET that got no answer is recorded", record("GET", "/api/notifications/unread-count", 0, t0 + 300_004), true);
  eq("poll: a 404 is recorded", record("GET", "/api/notifications/unread-count", 404, t0 + 300_005), true);
  eq("poll: a POST is always recorded", record("POST", "/api/jobs", 200, t0 + 10), true);
  eq("poll: ... and so is its repeat", record("post", "/api/jobs", 200, t0 + 11), true);
  eq("poll: method case does not matter", record("get", "/api/notifications/unread-count", 200, t0 + 300_010), false);
  const many = createPollFilter(300_000);
  for (let i = 0; i < 1000; i++) many("GET", `/api/x/${i}`, 200, t0);
  eq("poll: memory stays bounded and still answers", many("GET", "/api/x/new", 200, t0 + 1), true);
  // the window keeps what the person did: 100 polls and 3 clicks leave the clicks
  const gate = createPollFilter(300_000);
  const window50 = [];
  const push = (kind, ok) => { if (ok) window50.push(kind); if (window50.length > 50) window50.shift(); };
  push("click", true);
  for (let i = 0; i < 100; i++) push("poll", gate("GET", "/api/notifications/unread-count", 200, t0 + i * 3000));
  push("click", true);
  eq("poll: 100 polls do not push a click out of the last 50", window50.filter((k) => k === "click").length, 2);
}

const total = passed + failures.length;
if (failures.length > 0) {
  console.error(`FAILED ${failures.length} of ${total} checks:`);
  for (const f of failures) console.error(`  - ${f}`);
  process.exit(1);
}
console.log(`OK: ${passed} of ${total} checks passed`);
