// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { Search } from "@/components/admin/ui";
import { Select, Table, cx, type Column } from "@/components/shell";
import { PAGE_SIZE, isoAgo, qs, useDebounced, useDx, userHref } from "./api";
import type { Paged, UserRow } from "./types";
import { FilterBar, ListPager, LoadError, When } from "./ui";

const SORTS = [{ value: "last_active", label: "Most recently active" }, { value: "errors", label: "Most errors" }, { value: "requests", label: "Most requests" }];
const WINDOWS = [
  { value: "", label: "Any time", ms: 0 },
  { value: "24h", label: "Active in 24 hours", ms: 86_400_000 },
  { value: "7d", label: "Active in 7 days", ms: 7 * 86_400_000 },
  { value: "30d", label: "Active in 30 days", ms: 30 * 86_400_000 },
];

const columns: Column<UserRow>[] = [
  { key: "user", header: "Person", cell: (u) => <span title={u.username}><span className="font-medium">{u.display_name || u.username}</span>{u.display_name && <span className="ml-2 text-[12px] text-[var(--muted)]">{u.username}</span>}</span> },
  { key: "last", header: "Last active", width: "132px", cell: (u) => <When iso={u.last_active} /> },
  { key: "requests", header: "Requests", width: "96px", align: "right", cell: (u) => <span className="tnum">{u.requests.toLocaleString()}</span> },
  { key: "errors", header: "Errors", width: "84px", align: "right", cell: (u) => <span className={cx("tnum", u.errors > 0 && "text-[var(--err)]")}>{u.errors.toLocaleString()}</span> },
  { key: "views", header: "Page views", width: "96px", align: "right", cell: (u) => <span className="tnum">{u.page_views.toLocaleString()}</span> },
  { key: "sessions", header: "Sessions", width: "92px", align: "right", cell: (u) => <span className="tnum">{u.sessions.toLocaleString()}</span> },
];

/** People who used the app, with their activity totals. Opening one shows their timeline, and that read is audited. */
export function UsersTab() {
  const router = useRouter();
  const [q, setQ] = useState("");
  const [sort, setSort] = useState("last_active");
  const [windowKey, setWindowKey] = useState("");
  const [since, setSince] = useState("");
  const [paging, setPaging] = useState({ key: "", offset: 0 });
  const dq = useDebounced(q).trim();
  const key = JSON.stringify([dq, sort, since]);
  const offset = paging.key === key ? paging.offset : 0;
  const list = useDx<Paged<UserRow>>(`/users${qs({ q: dq, sort, since, limit: PAGE_SIZE, offset })}`);
  const { data, error } = list;

  return (
    <div>
      <FilterBar>
        <Search value={q} onChange={setQ} placeholder="Search by name or username" className="w-full sm:w-[280px]" />
        <Select aria-label="Sort by" value={sort} onChange={setSort} options={SORTS} />
        <Select aria-label="Activity window" value={windowKey} onChange={(v) => { setWindowKey(v); const w = WINDOWS.find((x) => x.value === v); setSince(w && w.ms > 0 ? isoAgo(w.ms) : ""); }} options={WINDOWS} />
      </FilterBar>
      {error && !data ? <LoadError error={error} onRetry={list.refresh} what="people" /> : (
        <div className={list.fetching && data ? "opacity-70 transition-opacity" : undefined} aria-busy={list.fetching}>
          <Table columns={columns} rows={data?.items ?? []} rowKey={(u) => u.user_id} loading={!data} minWidth={720} onRowClick={(u) => router.push(userHref(u.user_id))}
            empty={<p className="px-3 py-10 text-center text-[var(--muted)]">{dq || since ? "No one matches these filters." : "No activity recorded for anyone yet."}</p>} />
          <ListPager total={data?.total ?? 0} offset={offset} onOffset={(o) => setPaging({ key, offset: o })} label="people" />
        </div>
      )}
    </div>
  );
}
