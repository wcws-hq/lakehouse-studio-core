// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { Copy, CopyPlus, ExternalLink, FileCode, MoreVertical, Pencil, Sparkles, Star, Tag, Trash2 } from "lucide-react";
import { Button, IconButton, IconTile, Menu, copyText, type MenuEntry } from "@/components/shell";
import { ownerLabel } from "@/components/workspace/privacy";
import { fullDate, timeAgo } from "../format";
import { DetailsPanel, Fact, Facts, FavoriteStar, PanelSection, TagBadges } from "./ListParts";
import type { ListedQuery } from "./types";

const queryUrl = (q: { id: string }) => `${window.location.origin}/sql?saved=${q.id}`;

/** Row-menu entries shared by the Queries table and the details panel. */
export function queryMenu(q: ListedQuery, a: {
  rename: () => void; clone: () => void; favorite: () => void; tags: () => void; remove: () => void;
}): MenuEntry[] {
  return [
    { label: "Open in new browser tab", icon: <ExternalLink />, onSelect: () => window.open(`/sql?saved=${q.id}`, "_blank", "noopener") },
    { label: "Copy URL/query ID", icon: <Copy />, items: [
      { label: "Copy URL", onSelect: () => void copyText(queryUrl(q), "URL") },
      { label: "Copy query ID", onSelect: () => void copyText(q.id, "Query ID") },
    ] },
    { type: "separator" },
    { label: "Rename", icon: <Pencil />, onSelect: a.rename },
    { label: "Edit query tags", icon: <Tag />, onSelect: a.tags },
    { label: "Clone", icon: <CopyPlus />, onSelect: a.clone },
    { type: "separator" },
    { label: q.favorite ? "Remove from favorites" : "Add to favorites", icon: <Star />, onSelect: a.favorite },
    { type: "separator" },
    { label: "Delete", icon: <Trash2 />, danger: true, onSelect: a.remove },
  ];
}

/** Right-hand "Query details" panel: facts, tags and a read-only look at the statement. */
export function QueryPanel({ q, items, onClose, onFavorite, onTags, onSummarize }: {
  q: ListedQuery; items: MenuEntry[]; onClose: () => void; onFavorite: () => void; onTags: () => void; onSummarize: () => void;
}) {
  return (
    <DetailsPanel label="Query details" heading="Query details" onClose={onClose}
      menu={<Menu align="end" items={items} trigger={<IconButton label="More actions" icon={<MoreVertical />} size="sm" />} />}>
      <div className="mt-3 flex items-start gap-3">
        <IconTile icon={<FileCode />} hue="cyan" size="lg" glow />
        <div className="min-w-0 flex-1 text-[16px] font-semibold leading-6 [overflow-wrap:anywhere]">
          {q.name}
          <button type="button" aria-label={q.favorite ? "Remove from favorites" : "Add to favorites"} onClick={onFavorite}
            className="ml-2 inline-flex cursor-pointer align-middle text-[var(--muted)] hover:text-[var(--text)]">
            <FavoriteStar on={q.favorite} />
          </button>
        </div>
      </div>

      <PanelSection title="About this query">
        <Facts>
          <Fact label="Owner">{ownerLabel(q.owner)}</Fact>
          <Fact label="Created">{fullDate(q.created_at)}</Fact>
          <Fact label="Modified"><span title={fullDate(q.updated_at)}>{timeAgo(q.updated_at)}</span></Fact>
          <Fact label="Engine">{q.engine ?? "duckdb"}{q.schema_name ? `, schema ${q.schema_name}` : ""}</Fact>
          <Fact label="Runs">{q.usage} in the last 30 days</Fact>
        </Facts>
      </PanelSection>

      <PanelSection title="Tags" action={<Button variant="link" onClick={onTags}>{q.tags.length ? "Edit" : "Add tags"}</Button>}>
        <TagBadges tags={q.tags} max={q.tags.length} wrap />
      </PanelSection>

      <PanelSection title="Statement" action={<Button variant="link" onClick={() => void copyText(q.statement, "SQL")}>Copy</Button>}>
        <pre className="mono max-h-[220px] overflow-auto whitespace-pre-wrap rounded-lg border border-[var(--divider)] bg-[var(--surface-1)] p-3 text-[12px] leading-[18px] [overflow-wrap:anywhere]">{q.statement || "Empty statement"}</pre>
      </PanelSection>

      <div className="mt-5 flex gap-2">
        <Button variant="primary" href={`/sql?saved=${q.id}`} className="flex-1">Open</Button>
        <Button icon={<Sparkles className="text-[var(--accent-2)]" />} onClick={onSummarize}>Summarize</Button>
      </div>
    </DetailsPanel>
  );
}
