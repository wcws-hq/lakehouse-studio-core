// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Binary, Check, ChartColumn, ChevronLeft, ChevronRight, Code, Database, Gauge, Layers, Plus, Route, SlidersHorizontal, TriangleAlert } from "lucide-react";
import { api } from "@/app/lib";
import { useHasPermission } from "@/components/auth/session";
import { Badge, Button, IconButton, IconTile, Menu, Table, Tooltip, cx, hueBg, hueColor, hueLine, toast, type Hue, type SortState } from "@/components/shell";
import { Banner, CheckToggle, EmptyState, SearchBox } from "@/components/ml/ui";
import type { ModelRow, Overview } from "../types";
import { GATEWAY_DENIED, fmtDate, gatewayHref } from "./ui";

const PAGE_SIZE = 25;
const BANNER_KEY = "lh-gateway-banner-dismissed";
const FEATURED_HUES: Hue[] = ["violet", "cyan", "emerald", "amber"];

type Filters = { kind: "all" | "chat" | "embedding"; state: "any" | "enabled" | "disabled" };

function ConfigIcon({ href, label, icon, hue, active }: { href: string; label: string; icon: React.ReactNode; hue: Hue; active: boolean }) {
  return (
    <Tooltip label={label}>
      <Link href={href} aria-label={label} onClick={(e) => e.stopPropagation()}
        style={active ? { color: hueColor(hue), background: hueBg(hue), boxShadow: `inset 0 0 0 1px ${hueLine(hue)}` } : undefined}
        className={cx("inline-flex size-6 items-center justify-center rounded-md transition-colors [&_svg]:size-3.5", !active && "bg-[var(--hover)] text-[var(--muted)] hover:text-[var(--text)]")}>
        {icon}
      </Link>
    </Tooltip>
  );
}

function Pagination({ page, pages, onPage }: { page: number; pages: number; onPage: (p: number) => void }) {
  return (
    <div className="flex items-center justify-end gap-1 py-4">
      {pages > 1 && <IconButton label="Previous page" icon={<ChevronLeft />} disabled={page === 0} onClick={() => onPage(page - 1)} />}
      {Array.from({ length: pages }, (_, i) => (
        <button key={i} type="button" aria-current={i === page ? "page" : undefined} onClick={() => onPage(i)}
          className={cx("h-8 min-w-8 cursor-pointer rounded px-1.5 text-[13px] font-medium", i === page ? "bg-[var(--accent-bg)] text-[var(--accent-text)] shadow-[inset_0_0_0_1px_var(--accent-line)]" : "text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]")}>{i + 1}</button>
      ))}
      {pages > 1 && <IconButton label="Next page" icon={<ChevronRight />} disabled={page >= pages - 1} onClick={() => onPage(page + 1)} />}
    </div>
  );
}

const TILE = "flex min-w-0 flex-col gap-2.5 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-3 text-left shadow-[var(--shadow-card)] transition-[border-color,background-color,transform] hover:-translate-y-px hover:border-[var(--border)] hover:bg-[var(--surface-2)]";

export default function ModelsTab({ data, reload, goKeys }: { data: Overview; reload: () => void; goKeys: () => void }) {
  const [q, setQ] = useState("");
  const [mine, setMine] = useState(false);
  const [filters, setFilters] = useState<Filters>({ kind: "all", state: "any" });
  const [sort, setSort] = useState<SortState>({ key: "modified", dir: "desc" });
  const [page, setPage] = useState(0);
  const [dismissed, setDismissed] = useState(() => typeof window !== "undefined" && window.localStorage.getItem(BANNER_KEY) === "1");
  const [ollamaBusy, setOllamaBusy] = useState(false);
  const isAdmin = useHasPermission("admin.manage"); // every change to the gateway needs it; the server answers 403 otherwise

  const served = new Set(data.models.map((m) => m.alias));
  const addable = data.ollama.models.filter((m) => !served.has(m.name));

  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const list = data.models.filter((m) =>
      (!needle || `${m.alias} ${m.provider_name} ${isAdmin ? m.upstream : ""}`.toLowerCase().includes(needle)) &&
      (!mine || m.created_by === data.me) &&
      (filters.kind === "all" || m.kind === filters.kind) &&
      (filters.state === "any" || (filters.state === "enabled") === (m.enabled && m.provider_enabled)));
    const dir = sort.dir === "asc" ? 1 : -1;
    const key: Record<string, (m: ModelRow) => string | number> = { name: (m) => m.alias.toLowerCase(), tokens: (m) => m.tokens_7d, modified: (m) => m.updated_at };
    return [...list].sort((a, b) => (key[sort.key](a) < key[sort.key](b) ? -dir : key[sort.key](a) > key[sort.key](b) ? dir : 0));
  }, [data.models, data.me, isAdmin, q, mine, filters, sort]);

  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const visible = rows.slice(Math.min(page, pages - 1) * PAGE_SIZE, (Math.min(page, pages - 1) + 1) * PAGE_SIZE);
  // Someone who does not administer the gateway gets each endpoint's name, kind and provider only (no token counts, creators or timestamps), so they are listed by name.
  const featured = [...data.models].sort(isAdmin ? (a, b) => b.tokens_7d - a.tokens_7d || b.updated_at.localeCompare(a.updated_at) : (a, b) => a.alias.localeCompare(b.alias)).slice(0, 4);
  const filtersOn = filters.kind !== "all" || filters.state !== "any";

  async function addOllama(names: string[]) {
    setOllamaBusy(true);
    try { await api("/api/gateway/models/ollama", { method: "POST", body: JSON.stringify({ names }) }); toast.success(`Added ${names.length} Ollama model${names.length === 1 ? "" : "s"}`); reload(); } catch (e) { toast.error(e); } finally { setOllamaBusy(false); }
  }

  const pick = <K extends keyof Filters>(k: K, v: Filters[K], label: string, current: Filters[K]) => ({ label, icon: current === v ? <Check /> : <span />, onSelect: () => { setFilters((f) => ({ ...f, [k]: v })); setPage(0); } });

  return (
    <div>
      {!dismissed && (
        <Banner onDismiss={() => { window.localStorage.setItem(BANNER_KEY, "1"); setDismissed(true); }}>
          <strong>New!</strong> Every endpoint now has its own rate limits, fallbacks, usage metrics and permissions. Open an endpoint to set them up.
        </Banner>
      )}
      {data.ollama.running && addable.length > 0 && (
        <Banner>
          <div className="flex flex-wrap items-center gap-3">
            <span className="min-w-0 flex-1 basis-48">
              Ollama is running at {data.ollama.url.replace("http://", "")} with {addable.length} model{addable.length === 1 ? "" : "s"} the gateway does not serve yet:{" "}
              <span className="mono text-[12px]">{addable.map((m) => m.name).join(", ")}</span>.
            </span>
            <Button variant="primary" size="sm" loading={ollamaBusy} disabled={!isAdmin} title={isAdmin ? undefined : GATEWAY_DENIED} onClick={() => addOllama(addable.map((m) => m.name))}>Add {addable.length === 1 ? "it" : `all ${addable.length}`}</Button>
          </div>
        </Banner>
      )}

      <div className="mb-4 grid grid-cols-5 gap-3 max-md:grid-cols-[repeat(auto-fit,minmax(150px,1fr))]">
        <button type="button" onClick={goKeys} disabled={!isAdmin} title={isAdmin ? undefined : "Virtual keys are managed by workspace admins."} className={cx(TILE, isAdmin ? "cursor-pointer" : "cursor-not-allowed opacity-60")}>
          <span className="flex items-center gap-2"><IconTile icon={<Code />} hue="blue" size="sm" /><span className="font-medium">API access</span></span>
          <span className="text-[12px] leading-4 text-[var(--muted)]">Create virtual keys and call every endpoint with any OpenAI client</span>
        </button>
        {featured.map((m, i) => (
          <Link key={m.id} href={gatewayHref(m.alias)} className={TILE}>
            <span className="flex items-center gap-2"><IconTile icon={m.kind === "embedding" ? <Binary /> : <Layers />} hue={FEATURED_HUES[i % FEATURED_HUES.length]} size="sm" /><span className="truncate font-medium">{m.alias}</span></span>
            <span className="truncate text-[12px] leading-4 text-[var(--muted)]">{m.kind === "embedding" ? "Embedding" : "Chat"} model served from {m.provider_name}</span>
          </Link>
        ))}
      </div>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <Menu trigger={<IconButton label="Filters" icon={<SlidersHorizontal />} active={filtersOn} className="size-8 border border-[var(--control-border)]" />} items={[
          { type: "label", label: "Type" },
          pick("kind", "all", "All types", filters.kind), pick("kind", "chat", "Chat", filters.kind), pick("kind", "embedding", "Embedding", filters.kind),
          { type: "separator" },
          { type: "label", label: "Status" },
          pick("state", "any", "Any status", filters.state), pick("state", "enabled", "Enabled", filters.state), pick("state", "disabled", "Disabled", filters.state),
        ]} />
        <SearchBox value={q} onChange={(v) => { setQ(v); setPage(0); }} placeholder="Search by name or destination" className="w-[420px] max-w-full" />
        <CheckToggle checked={mine} onChange={(v) => { setMine(v); setPage(0); }}>Owned by me</CheckToggle>
        <Button className="ml-auto" variant="primary" icon={<Plus />} href="/ai-gateway/create" disabled={!isAdmin} title={isAdmin ? undefined : GATEWAY_DENIED}>Model</Button>
      </div>

      <Table
        rows={visible} rowKey={(m) => m.id} sort={sort} onSort={(s) => { setSort(s); setPage(0); }}
        columns={[
          { key: "name", header: "Name", width: "22%", sortable: true, cell: (m) => (
            <span className="flex min-w-0 items-center gap-2">
              <IconTile icon={m.kind === "embedding" ? <Binary /> : <Layers />} hue={m.kind === "embedding" ? "cyan" : "violet"} size="sm" />
              <Link href={gatewayHref(m.alias)} className="truncate font-medium text-[var(--link)] hover:underline">{m.alias}</Link>
              {!m.provider_enabled && <Tooltip label="The provider of this endpoint is turned off"><span className="text-[var(--warn)] [&_svg]:size-4"><TriangleAlert /></span></Tooltip>}
              {m.kind === "embedding" && <Badge tone="cyan">Embedding</Badge>}
              {m.enabled ? data.default_model === m.alias && <Badge tone="info">Default</Badge> : <Badge>Off</Badge>}
            </span>
          ) },
          { key: "config", header: "Configuration", width: "12%", cell: (m) => !isAdmin ? <span className="text-[var(--muted)]">-</span> : (
            <span className="flex gap-1">
              <ConfigIcon href={gatewayHref(m.alias, "rate-limits")} label={m.has_rate_limits ? "Rate limits set" : "No rate limits"} icon={<Gauge />} hue="amber" active={m.has_rate_limits} />
              <ConfigIcon href={gatewayHref(m.alias, "metrics")} label="Usage metrics" icon={<ChartColumn />} hue="cyan" active={m.requests_7d > 0} />
              <ConfigIcon href={gatewayHref(m.alias, "routing")} label={m.has_fallbacks || m.routes.length ? "Fallbacks or workspace routes configured" : "Routing"} icon={<Route />} hue="violet" active={m.has_fallbacks || m.routes.length > 0} />
            </span>
          ) },
          { key: "tokens", header: "Total tokens (7d)", width: "11%", align: "right", sortable: true, cell: (m) => (isAdmin ? m.tokens_7d.toLocaleString() : "-") },
          { key: "loc", header: "Location", width: "17%", cell: (m) => <span className="flex items-center gap-2"><Database size={16} className="shrink-0 text-[var(--muted)]" /><span className="truncate">{m.provider_name}</span></span> },
          { key: "by", header: "Created by", width: "13%", cell: (m) => m.created_by ?? "-" },
          { key: "tags", header: "Tags", width: "12%", cell: (m) => {
            const t = Object.entries(m.tags);
            return t.length ? <Badge className="max-w-full"><span className="truncate">{t[0][0]}: {t[0][1]}{t.length > 1 ? ` +${t.length - 1}` : ""}</span></Badge> : <span className="text-[var(--muted)]">-</span>;
          } },
          { key: "modified", header: "Last modified", width: "13%", sortable: true, cell: (m) => (isAdmin ? fmtDate(m.updated_at) : "-") },
        ]}
        empty={data.models.length === 0 ? (
          <EmptyState art="list" title="No model endpoints yet"
            description="An endpoint serves one provider model under a name any OpenAI client can call. Add a provider model or one of your local Ollama models."
            action={<Button variant="primary" icon={<Plus />} href="/ai-gateway/create" disabled={!isAdmin} title={isAdmin ? undefined : GATEWAY_DENIED}>Model</Button>} />
        ) : <EmptyState art="search" compact title="No models match" description="Change the search or the filters." />}
      />
      {rows.length > 0 && <Pagination page={Math.min(page, pages - 1)} pages={pages} onPage={setPage} />}
    </div>
  );
}
