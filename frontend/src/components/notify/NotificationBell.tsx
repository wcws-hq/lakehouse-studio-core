// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { AlertTriangle, Bell, BellRing, CheckCheck, CircleCheck, GitBranch, LayoutDashboard, Settings, Trash2, X, type LucideIcon } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/app/lib";
import { Button, EmptyState, IconButton, Popover, Spinner, cx, toast } from "@/components/shell";
import { NOTIFY_CHANGED, relativeTime } from "./format";
import type { AppNotification, NotificationList } from "./types";

const POLL_MS = 30_000;

const EVENT_ICON: Record<string, LucideIcon> = {
  "job.failed": AlertTriangle,
  "job.succeeded": CircleCheck,
  "alert.triggered": BellRing,
  "dashboard.published": LayoutDashboard,
  "dashboard.refreshed": LayoutDashboard,
  "model_endpoint.error": AlertTriangle,
  "git.push": GitBranch,
};
const EVENT_TONE: Record<string, string> = {
  "job.failed": "text-[var(--err)]",
  "job.succeeded": "text-[var(--ok)]",
  "model_endpoint.error": "text-[var(--err)]",
  "alert.triggered": "text-[var(--warn)]",
};

/** Unread count, refreshed every 30 seconds, when the window regains focus and when the settings page creates notifications. */
export function useUnreadCount() {
  const [unread, setUnread] = useState(0);
  const refresh = useCallback(() => api<{ unread: number }>("/api/notifications/unread-count").then((r) => setUnread(r.unread)).catch(() => undefined), []);
  useEffect(() => {
    refresh();
    const timer = setInterval(refresh, POLL_MS);
    window.addEventListener("focus", refresh);
    window.addEventListener(NOTIFY_CHANGED, refresh);
    return () => {
      clearInterval(timer);
      window.removeEventListener("focus", refresh);
      window.removeEventListener(NOTIFY_CHANGED, refresh);
    };
  }, [refresh]);
  return { unread, setUnread, refresh };
}

export default function NotificationBell() {
  const router = useRouter();
  const anchor = useRef<HTMLButtonElement>(null);
  const { unread, setUnread, refresh } = useUnreadCount();
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<AppNotification[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [next, setNext] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);

  const load = useCallback(() => api<NotificationList>("/api/notifications?page_size=20")
    .then((r) => { setItems(r.items); setNext(r.next_page_token ?? null); setUnread(r.unread); setError(null); })
    .catch((e: Error) => setError(e.message)), [setUnread]);

  const more = async () => {
    if (!next) return;
    setLoadingMore(true);
    try {
      const r = await api<NotificationList>(`/api/notifications?page_size=20&page_token=${encodeURIComponent(next)}`);
      setItems((cur) => [...(cur ?? []), ...r.items]);
      setNext(r.next_page_token ?? null);
    } catch (e) {
      toast.error(e);
    } finally {
      setLoadingMore(false);
    }
  };

  useEffect(() => {
    if (!open) return;
    load();
    window.addEventListener(NOTIFY_CHANGED, load);
    return () => window.removeEventListener(NOTIFY_CHANGED, load);
  }, [open, load]);

  const act = async (run: () => Promise<unknown>) => {
    try { await run(); } catch (e) { toast.error(e); }
    await load();
    refresh();
  };

  const openItem = async (n: AppNotification) => {
    if (n.read_at === null) await act(() => api(`/api/notifications/${n.id}/read`, { method: "POST" }));
    setOpen(false);
    if (n.url && n.url.startsWith("/")) router.push(n.url);
  };

  const hasRead = (items ?? []).some((n) => n.read_at !== null);
  const label = unread > 0 ? `Notifications, ${unread} unread` : "Notifications";

  return (
    <>
      <span className="relative inline-flex">
        <IconButton ref={anchor} data-tour="notifications" label={label} icon={<Bell />} active={open} onClick={() => setOpen((o) => !o)} aria-haspopup="dialog" aria-expanded={open} className="max-md:size-10" />
        {unread > 0 && (
          <span aria-hidden data-testid="unread-badge"
            className="pointer-events-none absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-[var(--err)] px-1 text-[10px] font-semibold leading-none text-[var(--accent-fg)]">
            {unread > 99 ? "99+" : unread}
          </span>
        )}
      </span>
      <Popover anchorRef={anchor} open={open} onClose={() => setOpen(false)} align="end" role="dialog" label="Notifications" className="w-[400px] max-w-[calc(100vw-16px)]">
        <div className="flex items-center gap-2 border-b border-[var(--border)] px-4 py-2.5">
          <h2 className="text-[14px] font-semibold">Notifications</h2>
          {unread > 0 && <span className="text-[12px] text-[var(--muted)]">{unread} unread</span>}
          <Button variant="ghost" size="sm" className="ml-auto" icon={<CheckCheck />} disabled={unread === 0}
            onClick={() => act(() => api("/api/notifications/read-all", { method: "POST" }))}>Mark all read</Button>
        </div>
        {error && <div role="alert" className="border-b border-[var(--border)] px-4 py-2 text-[var(--err)]">{error}</div>}
        <div className="max-h-[420px] overflow-auto">
          {items === null && !error && <div className="flex justify-center py-10"><Spinner /></div>}
          {items !== null && items.length === 0 && <EmptyState compact title="No notifications yet" description="Job failures, alerts and published dashboards show up here when you have turned them on." />}
          {items?.map((n) => {
            const Icon = EVENT_ICON[n.event] ?? Bell;
            const isUnread = n.read_at === null;
            return (
              <div key={n.id} data-unread={isUnread} className="group flex items-start gap-1 border-b border-[var(--border)] last:border-b-0 hover:bg-[var(--hover)]">
                <button type="button" onClick={() => openItem(n)} className="flex min-w-0 flex-1 cursor-pointer items-start gap-3 px-4 py-3 text-left">
                  <Icon size={16} className={cx("mt-0.5 shrink-0", EVENT_TONE[n.event] ?? "text-[var(--muted)]")} aria-hidden />
                  <span className="min-w-0 flex-1">
                    <span className={cx("block truncate", isUnread && "font-semibold")}>{n.title}</span>
                    {n.body && <span className="line-clamp-2 break-words text-[var(--muted)]">{n.body}</span>}
                    <span className="mt-0.5 block text-[12px] text-[var(--muted)]">{relativeTime(n.created_at)}</span>
                  </span>
                  {isUnread && <span className="mt-1.5 size-2 shrink-0 rounded-full bg-[var(--accent)]" role="img" aria-label="Unread" />}
                </button>
                <IconButton label="Delete notification" size="sm" icon={<X />} className="mr-2 mt-3 opacity-60 hover:opacity-100 focus-visible:opacity-100"
                  onClick={() => act(() => api(`/api/notifications/${n.id}`, { method: "DELETE" }))} />
              </div>
            );
          })}
          {next && (
            <div className="flex justify-center border-t border-[var(--border)] py-2">
              <Button variant="ghost" size="sm" loading={loadingMore} onClick={more}>Load more</Button>
            </div>
          )}
        </div>
        <div className="flex items-center gap-2 border-t border-[var(--border)] px-2 py-1.5">
          <Button variant="ghost" size="sm" icon={<Trash2 />} disabled={!hasRead}
            onClick={() => act(() => api("/api/notifications", { method: "DELETE" }))}>Clear read</Button>
          <Link href="/settings/user/notifications" onClick={() => setOpen(false)}
            className="ml-auto inline-flex h-6 items-center gap-1.5 rounded px-2 text-[var(--link)] hover:bg-[var(--hover)]"><Settings size={14} aria-hidden />Notification settings</Link>
        </div>
      </Popover>
    </>
  );
}
