// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useEffect, useRef, useState, type ChangeEvent, type FormEvent, type ReactNode } from "react";
import { ArrowUpRight, Check, LoaderCircle, TriangleAlert } from "lucide-react";
import Reveal from "./Reveal";
import { TEAM_SIZES, fetchForm, submitRequest, type FormInfo, type RequestBody, type SubmitResult } from "./accessApi";

const FIELDS = ["name", "email", "company", "role", "team_size", "intent", "consent"] as const;
type Field = (typeof FIELDS)[number];
type Values = { name: string; email: string; company: string; role: string; team_size: string; intent: string; consent: boolean; website: string };
type Errors = Partial<Record<Field, string>>;
type Notice = { tone: "error" | "limited"; text: string } | null;

const EMPTY: Values = { name: "", email: "", company: "", role: "", team_size: "", intent: "", consent: false, website: "" };
// The limits and rules the server enforces (backend/app/access_requests/service.py), so most mistakes are caught before a request is sent.
const LIMITS = { name: 100, company: 120, role: 80, intent: 1000 } as const;
const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
const LINK = /(https?:\/\/|www\.)/i;
const CLOSED = "Requests are closed, contact your administrator.";
const fieldId = (f: Field) => `fw-req-${f}`;

/** The problem with a short text field, or undefined: too long, angle brackets or a link (the server refuses all three). */
function textProblem(value: string, limit: number): string | undefined {
  if (value.length > limit) return `Use at most ${limit} characters.`;
  if (/[<>]/.test(value)) return "Remove angle brackets.";
  if (LINK.test(value)) return "Remove the link.";
  return undefined;
}

function validate(v: Values): Errors {
  const e: Errors = {};
  const name = v.name.trim();
  const company = v.company.trim();
  const role = v.role.trim();
  const intent = v.intent.trim();
  const email = v.email.trim();
  if (!name) e.name = "Enter your name.";
  else if (name.length === 1) e.name = "Enter your full name.";
  else e.name = textProblem(name, LIMITS.name);
  if (!EMAIL.test(email) || email.length > 320) e.email = "Enter a valid work email.";
  if (!company) e.company = "Enter your company.";
  else e.company = textProblem(company, LIMITS.company);
  e.role = textProblem(role, LIMITS.role);
  if (intent.length > LIMITS.intent) e.intent = `Use at most ${LIMITS.intent} characters.`;
  else if (/[<>]/.test(intent)) e.intent = "Remove angle brackets.";
  else if ((intent.match(new RegExp(LINK.source, "gi")) ?? []).length > 2) e.intent = "Use at most two links.";
  if (!v.consent) e.consent = "Please agree so we can review your request.";
  for (const f of FIELDS) if (!e[f]) delete e[f];
  return e;
}

/** "45 seconds", "3 minutes", "2 hours": the wait the server asked for, in the largest unit that keeps it honest. */
function span(seconds: number): string {
  if (seconds < 90) return `${seconds} second${seconds === 1 ? "" : "s"}`;
  if (seconds < 5400) return `${Math.ceil(seconds / 60)} minutes`;
  return `${Math.ceil(seconds / 3600)} hours`;
}

/** Holds until the form's token is old enough for the server to accept it (it refuses one younger than `min_seconds`). */
async function waitForToken(state: FormInfo): Promise<void> {
  const wait = state.fetchedAt + state.minSeconds * 1000 - Date.now();
  if (wait > 0) await new Promise<void>((resolve) => setTimeout(resolve, wait + 150));
}

function Row({ id, label, optional, hint, error, children }: { id: string; label: string; optional?: boolean; hint?: string; error?: string; children: ReactNode }) {
  return (
    <div>
      <label htmlFor={id} className="fw-label">{label}{optional && <span className="font-normal text-[var(--muted)]"> (optional)</span>}</label>
      {children}
      {hint && !error && <p id={`${id}-hint`} className="fw-hint">{hint}</p>}
      {error && <p id={`${id}-error`} className="fw-field-error">{error}</p>}
    </div>
  );
}

/**
 * The request-access form. The signed token it needs is fetched only once the section is within 600px of the viewport. A token the server calls bad,
 * expired or too fast is replaced once, automatically, and the request is sent again after the waiting time the server asked for. The submit button
 * is disabled while a request is in flight, and a ref guards against a second submit that races the state update. A 202 is the same answer for every
 * email, so the success view says nothing about the address.
 */
export default function RequestAccess() {
  const [values, setValues] = useState<Values>(EMPTY);
  const [errors, setErrors] = useState<Errors>({});
  const [notice, setNotice] = useState<Notice>(null);
  const [sending, setSending] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [closed, setClosed] = useState(false);
  const [until, setUntil] = useState<number | null>(null);
  const [now, setNow] = useState(0);
  const root = useRef<HTMLElement>(null);
  const doneHeading = useRef<HTMLHeadingElement>(null);
  const info = useRef<FormInfo | null>(null);
  const loading = useRef<Promise<FormInfo | null> | null>(null);
  const busy = useRef(false);

  /** Loads the form state once at a time; every caller that arrives meanwhile shares the same request. */
  function load(): Promise<FormInfo | null> {
    loading.current ??= fetchForm().then((next) => {
      loading.current = null;
      info.current = next;
      if (next && !next.open) setClosed(true);
      return next;
    });
    return loading.current;
  }

  useEffect(() => {
    const el = root.current;
    if (!el) return;
    if (typeof IntersectionObserver === "undefined") {
      void load();
      return;
    }
    const io = new IntersectionObserver((entries) => {
      if (!entries.some((e) => e.isIntersecting)) return;
      io.disconnect();
      void load();
    }, { rootMargin: "600px 0px" });
    io.observe(el);
    return () => io.disconnect();
  }, []);

  useEffect(() => {
    if (until === null) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [until]);

  useEffect(() => {
    if (done !== null) doneHeading.current?.focus();
  }, [done]);

  const remaining = until === null ? 0 : Math.max(0, Math.ceil((until - now) / 1000));
  const limited = until !== null && remaining > 0;
  const fieldProblems = FIELDS.some((f) => errors[f]);

  function set<K extends keyof Values>(key: K, value: Values[K]) {
    setValues((v) => ({ ...v, [key]: value }));
    setErrors((e) => (key in e ? { ...e, [key]: undefined } : e));
  }
  const onText = (key: keyof Values) => (e: ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => set(key, e.target.value as never);

  function focusFirst(e: Errors) {
    const first = FIELDS.find((f) => e[f]);
    if (first) document.getElementById(fieldId(first))?.focus();
  }

  /** Waits until the token is old enough, sends, and on a token error fetches a fresh one and sends once more. */
  async function send(retry: boolean): Promise<SubmitResult | "closed"> {
    const state = info.current ?? (await load());
    if (!state) return { kind: "network" };
    if (!state.open || !state.token) return "closed";
    await waitForToken(state);
    const body: RequestBody = {
      name: values.name.trim(), email: values.email.trim(), company: values.company.trim(), role: values.role.trim(),
      team_size: values.team_size, intent: values.intent.trim(), consent: values.consent, token: state.token, website: values.website,
    };
    const result = await submitRequest(body);
    if (result.kind !== "token") return result;
    info.current = null;
    const fresh = await load();
    if (fresh && !fresh.open) return "closed";
    return retry && fresh ? send(false) : result;
  }

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    if (busy.current || limited) return;
    const found = validate(values);
    setErrors(found);
    if (Object.keys(found).length > 0) {
      setNotice({ tone: "error", text: "Check the highlighted fields." });
      focusFirst(found);
      return;
    }
    busy.current = true;
    setSending(true);
    setNotice(null);
    try {
      const result = await send(true);
      if (result === "closed" || result.kind === "closed") setClosed(true);
      else if (result.kind === "ok") { setDone(result.message); setValues(EMPTY); }
      else if (result.kind === "invalid") {
        const fields: Errors = {};
        for (const f of FIELDS) if (result.fields[f]) fields[f] = result.fields[f];
        setErrors(fields);
        setNotice({ tone: "error", text: result.detail || "Check the highlighted fields." });
        focusFirst(fields);
      } else if (result.kind === "rate_limited") {
        setNow(Date.now());
        setUntil(Date.now() + (result.seconds ?? 60) * 1000);
        setNotice({ tone: "limited", text: result.seconds ? `Too many requests. Try again in ${span(result.seconds)}.` : "Too many requests. Try again later." });
      } else if (result.kind === "network") setNotice({ tone: "error", text: "We could not reach the server. Check your connection and try again." });
      else if (result.kind === "too_large") setNotice({ tone: "error", text: "Your message is too long. Shorten it and try again." });
      else if (result.kind === "token") setNotice({ tone: "error", text: "The form timed out. Send it again." });
      else if (result.kind === "refused") setNotice({ tone: "error", text: "The request was refused. Reload the page and try again." });
      else setNotice({ tone: "error", text: "Something went wrong on our side. Try again in a moment." });
    } finally {
      busy.current = false;
      setSending(false);
    }
  }

  const err = (f: Field) => errors[f];
  const describe = (f: Field, hint?: boolean) => (err(f) ? `${fieldId(f)}-error` : hint ? `${fieldId(f)}-hint` : undefined);

  let body: ReactNode;
  if (done !== null) {
    body = (
      <div className="flex min-h-[420px] flex-col items-start justify-center gap-4" role="status">
        <span className="grid size-12 place-items-center rounded-full border border-[var(--accent-4-line)] bg-[var(--accent-4-bg)] text-[var(--ok)]"><Check size={22} strokeWidth={1.75} aria-hidden /></span>
        <h3 ref={doneHeading} tabIndex={-1} className="text-[26px] font-semibold tracking-[-0.03em] outline-none">Request received</h3>
        <p className="max-w-[28rem] text-[16px] leading-[1.65] text-[var(--muted)]">{done}</p>
        <p className="text-[14px] text-[var(--muted)]">Already have an account? <Link href="/login" className="text-[color:var(--link)] underline">Sign in</Link>.</p>
      </div>
    );
  } else if (closed) {
    body = (
      <div className="flex min-h-[420px] flex-col items-start justify-center gap-4" role="status">
        <h3 className="text-[26px] font-semibold tracking-[-0.03em]">Requests are closed</h3>
        <p className="max-w-[28rem] text-[16px] leading-[1.65] text-[var(--muted)]">{CLOSED}</p>
        <Link href="/login" className="fw-btn fw-btn-quiet">Sign in</Link>
      </div>
    );
  } else {
    body = (
      <form onSubmit={(e) => void onSubmit(e)} noValidate aria-labelledby="fw-request-title" className="grid gap-5" aria-busy={sending}>
        <div className="grid gap-5 sm:grid-cols-2">
          <Row id={fieldId("name")} label="Name" error={err("name")}>
            <input id={fieldId("name")} name="name" value={values.name} onChange={onText("name")} className="fw-input" type="text" autoComplete="name" required aria-required maxLength={LIMITS.name + 20} aria-invalid={!!err("name")} aria-describedby={describe("name")} />
          </Row>
          <Row id={fieldId("email")} label="Work email" error={err("email")}>
            <input id={fieldId("email")} name="email" value={values.email} onChange={onText("email")} className="fw-input" type="email" inputMode="email" autoComplete="email" required aria-required aria-invalid={!!err("email")} aria-describedby={describe("email")} />
          </Row>
        </div>
        <div className="grid gap-5 sm:grid-cols-2">
          <Row id={fieldId("company")} label="Company" error={err("company")}>
            <input id={fieldId("company")} name="company" value={values.company} onChange={onText("company")} className="fw-input" type="text" autoComplete="organization" required aria-required maxLength={LIMITS.company + 20} aria-invalid={!!err("company")} aria-describedby={describe("company")} />
          </Row>
          <Row id={fieldId("role")} label="Role" optional error={err("role")}>
            <input id={fieldId("role")} name="role" value={values.role} onChange={onText("role")} className="fw-input" type="text" autoComplete="organization-title" maxLength={LIMITS.role + 20} aria-invalid={!!err("role")} aria-describedby={describe("role")} />
          </Row>
        </div>
        <Row id={fieldId("team_size")} label="Team size" optional error={err("team_size")}>
          <select id={fieldId("team_size")} name="team_size" value={values.team_size} onChange={onText("team_size")} className="fw-input" aria-invalid={!!err("team_size")} aria-describedby={describe("team_size")}>
            <option value="">Prefer not to say</option>
            {TEAM_SIZES.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
          </select>
        </Row>
        <Row id={fieldId("intent")} label="What do you want to do with Lakehouse Studio?" optional hint={`${values.intent.length} of ${LIMITS.intent} characters`} error={err("intent")}>
          <textarea id={fieldId("intent")} name="intent" value={values.intent} onChange={onText("intent")} className="fw-input" rows={4} aria-invalid={!!err("intent")} aria-describedby={describe("intent", true)} />
        </Row>

        {/* Honeypot: people never see or reach it, simple bots fill it in. */}
        <div className="fw-hp" aria-hidden="true">
          <label>Website<input type="text" name="website" tabIndex={-1} autoComplete="off" value={values.website} onChange={onText("website")} /></label>
        </div>

        <div>
          <div className="flex items-start gap-3">
            <input id={fieldId("consent")} name="consent" type="checkbox" className="fw-check" checked={values.consent} onChange={(e) => set("consent", e.target.checked)} aria-invalid={!!err("consent")} aria-describedby={describe("consent")} required aria-required />
            <label htmlFor={fieldId("consent")} className="text-[14px] leading-[1.55] text-[var(--muted)]">I agree that the operator of this installation may store these details to review my request.</label>
          </div>
          {err("consent") && <p id={`${fieldId("consent")}-error`} className="fw-field-error">{err("consent")}</p>}
        </div>

        <div aria-live="polite" className="empty:hidden">
          {notice && (
            <div role={notice.tone === "limited" ? "status" : "alert"} className={`flex items-start gap-3 rounded-2xl border px-4 py-3 text-[14px] leading-[1.5] text-[var(--text)] ${notice.tone === "limited" ? "border-[var(--accent-5-line)] bg-[var(--warn-bg)]" : "border-[var(--accent-6-line)] bg-[var(--err-bg)]"}`}>
              <TriangleAlert size={18} strokeWidth={1.5} aria-hidden className={`mt-0.5 shrink-0 ${notice.tone === "limited" ? "text-[var(--warn)]" : "text-[var(--err)]"}`} />
              <p>
                {notice.tone !== "limited" ? notice.text : limited ? (
                  <>
                    <span className="sr-only">{notice.text}</span>
                    <span aria-hidden>Too many requests. Try again in <span className="tnum">{span(remaining)}</span>.</span>
                  </>
                ) : "You can try again now."}
              </p>
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-4">
          <button type="submit" disabled={sending || limited} className="fw-btn ls-primary">
            {sending ? "Sending" : limited ? "Please wait" : notice?.tone === "error" && !fieldProblems ? "Try again" : "Request access"}
            <span className="fw-btn-icon">{sending ? <LoaderCircle size={18} strokeWidth={1.75} aria-hidden className="animate-spin" /> : <ArrowUpRight size={18} strokeWidth={1.75} aria-hidden />}</span>
          </button>
          <p className="text-[13px] leading-5 text-[var(--muted)]">An administrator reads every request.</p>
        </div>
      </form>
    );
  }

  return (
    <section ref={root} id="request-access" aria-labelledby="fw-request-title" className="relative scroll-mt-24 py-20 md:py-32">
      <div aria-hidden className="pointer-events-none absolute inset-x-0 top-0 -z-10 h-full [background:radial-gradient(55%_46%_at_50%_46%,color-mix(in_srgb,var(--accent)_14%,transparent),transparent_72%)]" />
      <div className="fw-wrap grid grid-cols-1 items-start gap-12 lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)] lg:gap-16">
        <Reveal className="max-w-[560px] lg:sticky lg:top-28">
          <p className="inline-flex rounded-full border border-[var(--line-strong)] bg-[var(--surface-2)] px-3 py-1 text-[11px] font-medium uppercase leading-4 tracking-[0.18em] text-[var(--muted)]">Request access</p>
          <h2 id="fw-request-title" className="mt-5 text-[34px] font-semibold leading-[1.1] tracking-[-0.04em] sm:text-[44px]">Ask for a place in the workspace.</h2>
          <p className="mt-4 text-[17px] leading-[1.65] text-[var(--muted)]">Tell us who you are and what you want to do. An administrator reviews the request, and if it fits you receive an invitation.</p>
          <p className="mt-6 text-[15px] leading-[1.65] text-[var(--muted)]">Already invited or approved? <Link href="/login" className="text-[color:var(--link)] underline">Sign in</Link>.</p>
        </Reveal>
        <Reveal delay={100}>
          <div className="fw-bezel">
            <div className="rounded-[20px] border border-[var(--line)] bg-[var(--surface-1)] p-6 shadow-[inset_0_1px_0_rgba(255,255,255,0.05)] sm:p-8">{body}</div>
          </div>
        </Reveal>
      </div>
    </section>
  );
}
