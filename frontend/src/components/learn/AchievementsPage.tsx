// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { CircleCheck, GraduationCap, Rocket, Share2, Trophy } from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { Badge, IconButton, IconTile, Page, PageHeader, Skeleton, copyText, cx, type Hue } from "@/components/shell";
import { ErrorBanner } from "@/components/workspace/ui";
import { SendFeedback } from "./Feedback";
import Hexagon from "./Hexagon";
import type { Achievement, AchievementsPayload } from "./types";
import { ProgressBar, announceAchievements, when } from "./ui";
import { useLearn } from "./useLearn";

const PER_ROW = 11;
const NEW_FOR_MS = 24 * 60 * 60 * 1000;

/** The honeycomb of every badge, unlocked ones first: rows of eleven with every second row shifted by half a badge. */
function HexGrid({ items }: { items: Achievement[] }) {
  const ordered = [
    ...items.filter((a) => a.unlocked_at !== null).sort((a, b) => (a.unlocked_at as string).localeCompare(b.unlocked_at as string)),
    ...items.filter((a) => a.unlocked_at === null),
  ];
  const rows: Achievement[][] = [];
  for (let i = 0; i < ordered.length; i += PER_ROW) rows.push(ordered.slice(i, i + PER_ROW));
  return (
    <div className="overflow-x-auto rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-5 shadow-[var(--shadow-card)]" role="list" aria-label="All achievements">
      <div className="mx-auto w-fit">
        {rows.map((row, r) => (
          <div key={r} className={cx("flex gap-2", r > 0 && "-mt-[7px]", r % 2 === 1 && "ml-[29px]")}>
            {row.map((a) => (
              <span key={a.id} role="listitem" title={`${a.title}: ${a.description}${a.unlocked_at ? "" : " (locked)"}`}>
                <Hexagon id={a.id} unlocked={a.unlocked_at !== null} size={50} />
              </span>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

function StatTile({ icon, hue, label, value, of, children }: { icon: ReactNode; hue: Hue; label: string; value: number; of: number; children?: ReactNode }) {
  return (
    <div className="flex items-center gap-3 rounded-xl border border-[var(--line)] bg-[var(--surface-1)] p-4 shadow-[var(--shadow-card)]">
      <IconTile icon={icon} hue={hue} size="lg" glow />
      <div className="min-w-0 flex-1">
        <div className="text-[12px] leading-4 text-[var(--muted)]">{label}</div>
        <div className="text-[22px] font-semibold leading-7 tabular-nums">{value}<span className="text-[14px] font-normal text-[var(--muted)]"> of {of}</span></div>
        {children}
      </div>
    </div>
  );
}

function Card({ a, now }: { a: Achievement; now: number }) {
  const unlocked = a.unlocked_at !== null;
  const fresh = unlocked && now - Date.parse(a.unlocked_at as string) < NEW_FOR_MS;
  return (
    <li className={cx("flex items-center gap-4 rounded-xl border p-4", unlocked ? "border-[var(--line-strong)] bg-[var(--surface-2)] shadow-[var(--shadow-card)]" : "border-[var(--line)] bg-[var(--surface-1)]")}>
      <Hexagon id={a.id} unlocked={unlocked} size={44} />
      <div className="min-w-0 flex-1">
        <div className={cx("flex items-center gap-2 font-semibold leading-5", !unlocked && "text-[var(--muted)]")}>
          {a.title}
          {fresh && <Badge tone="ok">New</Badge>}
        </div>
        <div className="text-[12px] leading-4 text-[var(--muted)]">{a.description}</div>
        {!unlocked && a.target > 1 && (
          <div className="mt-2 flex items-center gap-2">
            <div className="flex-1"><ProgressBar value={a.current} max={a.target} label={`${a.title} progress`} /></div>
            <span className="text-[12px] tabular-nums leading-4 text-[var(--muted)]">{a.current}/{a.target}</span>
          </div>
        )}
        {unlocked && (
          <div className="mt-1 flex items-center gap-1 text-[12px] text-[var(--muted)]">
            <CircleCheck size={14} className="text-[var(--ok)]" aria-hidden />{when(a.unlocked_at as string)}
          </div>
        )}
      </div>
      {unlocked && <IconButton label="Copy a share message" icon={<Share2 />} onClick={() => copyText(`I unlocked ${a.title} in Lakehouse Studio: ${a.description}.`, "Share message")} />}
    </li>
  );
}

function Group({ title, items, now }: { title: string; items: Achievement[]; now: number }) {
  return (
    <section className="mt-8" aria-label={title}>
      <div className="mb-3 flex items-center gap-2.5">
        <h3 className="text-[16px] font-semibold leading-6">{title}</h3>
        <Badge>{items.filter((a) => a.unlocked_at !== null).length} of {items.length}</Badge>
      </div>
      <ul className="grid grid-cols-1 gap-3 lg:grid-cols-2">{items.map((a) => <Card key={a.id} a={a} now={now} />)}</ul>
    </section>
  );
}

/** Placeholder with the shape of the page: three stat tiles, the honeycomb and a grid of cards. */
function AchievementsSkeleton() {
  return (
    <div role="status" aria-label="Loading">
      <div className="grid gap-3 md:grid-cols-3">{Array.from({ length: 3 }, (_, i) => <Skeleton key={i} className="h-[92px] w-full rounded-xl" />)}</div>
      <Skeleton className="mt-4 h-[190px] w-full rounded-xl" />
      <Skeleton className="mb-3 mt-8 h-5 w-48" />
      <div className="grid gap-3 lg:grid-cols-2">{Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-[84px] w-full rounded-xl" />)}</div>
    </div>
  );
}

export default function AchievementsPage() {
  const { data, error } = useLearn<AchievementsPayload>("/api/learn/achievements");
  const [now] = useState(() => Date.now());

  useEffect(() => {
    if (data) announceAchievements(data.new_achievements);
  }, [data]);

  const all = data?.achievements ?? [];
  const learning = all.filter((a) => a.group === "learning");
  const product = all.filter((a) => a.group === "product");
  const unlockedIn = (items: Achievement[]) => items.filter((a) => a.unlocked_at !== null).length;

  return (
    <Page maxWidth={1040} className="px-6 py-6">
      <PageHeader breadcrumb={[{ label: "Learn", href: "/learn" }, { label: "Achievements" }]} icon={<Trophy />} iconHue="amber" title="Achievements"
        description="Badges for finishing lessons and for what you build in the workspace." actions={<SendFeedback page="achievements" />} />

      {error && <ErrorBanner message={error} />}
      {!data && !error && <AchievementsSkeleton />}
      {data && (
        <>
          <div className="grid gap-3 md:grid-cols-3">
            <StatTile icon={<Trophy />} hue="amber" label="Unlocked" value={data.stats.achievements_unlocked} of={data.stats.achievements_total}>
              <div className="mt-1.5"><ProgressBar value={data.stats.achievements_unlocked} max={data.stats.achievements_total} label="All achievements" /></div>
            </StatTile>
            <StatTile icon={<GraduationCap />} hue="violet" label="Learning milestones" value={unlockedIn(learning)} of={learning.length} />
            <StatTile icon={<Rocket />} hue="cyan" label="Product achievements" value={unlockedIn(product)} of={product.length} />
          </div>
          <div className="mt-4"><HexGrid items={all} /></div>
          <Group title="Learning milestones" items={learning} now={now} />
          <Group title="Product achievements" items={product} now={now} />
        </>
      )}
    </Page>
  );
}
