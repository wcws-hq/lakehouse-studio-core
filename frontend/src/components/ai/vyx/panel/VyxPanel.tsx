// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Check, History, Maximize2, Minimize2, MoreVertical, SquarePen, X } from "lucide-react";
import { AI_NAME } from "@/lib/brand";
import { Button, Dialog, IconButton, IconTile, Menu, Skeleton, toast } from "@/components/shell";
import { ConfirmDialog } from "@/components/workspace/BrowserDialogs";
import { VyxIcon } from "../VyxIcon";
import SetupState from "../../SetupState";
import AnswerMarkdown, { type CodeActions } from "./AnswerMarkdown";
import MessageItem, { Working, type FindActions } from "./Cards";
import Composer, { type ComposerHandle } from "./Composer";
import EmptyChat from "./EmptyChat";
import HistoryView from "./HistoryView";
import { deleteChat } from "./api";
import { ATTEMPT_CHOICES, COMMANDS } from "./logic";
import { onPanelRequest, takePanelRequest } from "./requests";
import type { Attachments, TurnMode, VyxEditorBridge } from "./types";
import { useVyxChat } from "./useVyxChat";

type VyxPanelProps = {
  bridge: VyxEditorBridge;
  onClose(): void;
  expanded: boolean;
  onToggleExpand(): void;
};

const SHORTCUTS: [string, string][] = [
  ["Cmd+I", "Generate or edit SQL inline in the editor"],
  ["Enter", "Send the message"],
  ["Shift+Enter", "New line"],
  ["Up and Down", "Walk through your earlier messages"],
  ["Esc", "Close the @ or / list"],
];

/** Each tab has its own chat, so the whole panel state is rebuilt when the active tab changes. */
export function VyxPanel(props: VyxPanelProps) {
  return <PanelBody key={props.bridge.tabId} {...props} />;
}

function PanelBody({ bridge, onClose, expanded, onToggleExpand }: VyxPanelProps) {
  const chat = useVyxChat(bridge);
  const [view, setView] = useState<"chat" | "history">("chat");
  const [attached, setAttached] = useState<Attachments>({ query: true, results: false });
  const [helpOpen, setHelpOpen] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const composer = useRef<ComposerHandle>(null);

  const { messages, live, phase, busy, send, submit, runSql } = chat;
  const hasResults = bridge.lastResult() !== null;
  const notReady = !!chat.aiStatus && !chat.aiStatus.ready;
  const tables = bridge.tables();
  const queries = bridge.queries();

  useEffect(() => { if (pinned.current) bottom.current?.scrollIntoView({ block: "end" }); }, [messages, live, phase, view]);

  const actions: CodeActions = useMemo(() => ({
    insert: (sql) => bridge.insertSql(sql),
    run: (sql) => { void runSql(sql); },
    canRun: !busy && live === null,
  }), [bridge, busy, live, runSql]);

  const find: FindActions = useMemo(() => ({
    mention: (t) => composer.current?.insert(t),
    insert: (t) => bridge.insertSql(t),
    openQuery: (id) => bridge.openQuery(id),
  }), [bridge]);

  const sendMessage = useCallback((text: string, mode: TurnMode, a: Attachments) => { setView("chat"); void send({ text, mode, attached: a }); }, [send]);

  // A request from the editor (a quick action, Diagnose error) waits until this chat is loaded, has a model and is not in the middle of a run.
  useEffect(() => {
    if (chat.loading || notReady || busy) return;
    const take = () => {
      const r = takePanelRequest();
      if (r) sendMessage(r.text, r.mode, r.attached);
    };
    take();
    return onPanelRequest(take);
  }, [chat.loading, notReady, busy, sendMessage]);

  const lastWrite = useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) if (messages[i].type === "editor_write") return messages[i].id;
    return null;
  }, [messages]);

  async function deleteOpenChat() {
    const id = chat.chatId;
    if (!id) return;
    try {
      await deleteChat(id);
      toast.success("Chat deleted");
      chat.chatDeleted(id);
      setView("chat");
    } catch (e) { toast.error(e); }
  }

  const empty = messages.length === 0 && live === null && !busy;

  return (
    <aside aria-label={AI_NAME} className="flex h-full min-h-0 w-full flex-col bg-[var(--bg)]">
      <div className="flex h-12 shrink-0 items-center gap-1 border-b border-[var(--divider)] pl-2 pr-2">
        <IconButton label={expanded ? "Collapse panel" : "Expand panel"} icon={expanded ? <Minimize2 /> : <Maximize2 />} size="sm" onClick={onToggleExpand} />
        <IconTile icon={<VyxIcon />} hue="violet" size="sm" glow className="ml-1" />
        <h2 className="min-w-0 flex-1 truncate pl-1.5 text-[13px] font-semibold">{AI_NAME}</h2>
        <IconButton label="New chat" icon={<SquarePen />} size="sm" disabled={messages.length === 0 && !busy} onClick={() => { setView("chat"); void chat.newChat(); }} />
        <IconButton label="Chat history" icon={<History />} size="sm" active={view === "history"} onClick={() => setView((v) => (v === "history" ? "chat" : "history"))} />
        <Menu align="end" trigger={<IconButton label="More" icon={<MoreVertical />} size="sm" />}
          items={[
            { label: "Max fix attempts", items: ATTEMPT_CHOICES.map((n) => ({ label: String(n), trailing: n === chat.maxAttempts ? <Check size={16} /> : undefined, onSelect: () => chat.setMaxAttempts(n) })) },
            { label: "Reset permissions", description: "Ask before running queries again", disabled: !chat.allowAll && !chat.alwaysReadOnly, onSelect: () => { chat.resetPermissions(); toast.success("Permissions reset"); } },
            { type: "separator" },
            { label: "Commands and shortcuts", onSelect: () => setHelpOpen(true) },
            { label: "Delete this chat", danger: true, disabled: !chat.chatId, onSelect: () => setConfirmDelete(true) },
          ]} />
        <IconButton label={`Close ${AI_NAME}`} icon={<X />} size="sm" onClick={onClose} />
      </div>

      {view === "history" ? (
        <div className="min-h-0 flex-1">
          <HistoryView activeId={chat.chatId} onBack={() => setView("chat")}
            onOpen={async (id) => { await chat.openChat(id); setView("chat"); }} onDeleted={chat.chatDeleted} onClearedAll={chat.chatsCleared} />
        </div>
      ) : (
        <>
          <div ref={scroller} className="min-h-0 flex-1 overflow-auto"
            onScroll={(e) => { const el = e.currentTarget; pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48; }}>
            {chat.loading && (
              <div role="status" aria-label="Loading chat" className="flex flex-col gap-3 p-4">
                <Skeleton className="ml-auto h-8 w-2/3" /><Skeleton className="h-3 w-full" /><Skeleton className="h-3 w-5/6" /><Skeleton className="h-3 w-3/5" />
              </div>
            )}
            {chat.loadError && <div role="alert" className="flex items-center gap-2 px-4 py-3 text-[var(--err)]"><span className="min-w-0 flex-1">{chat.loadError}</span><Button size="sm" onClick={chat.retryLoad}>Retry</Button></div>}
            {!chat.loading && empty && <EmptyChat hasResults={hasResults} disabled={notReady || busy} onPick={sendMessage} />}
            {!chat.loading && !empty && (
              <div className="space-y-3 p-3">
                {messages.map((m) => (
                  <MessageItem key={m.id} message={m} busy={busy} actions={actions} find={find} onDecide={chat.decide} onUndo={chat.undo}
                    undoable={m.id === lastWrite && m.type === "editor_write" && bridge.getFullSql() === (m.after ?? m.sql)} />
                ))}
                {live !== null && live !== "" && <AnswerMarkdown actions={null}>{live}</AnswerMarkdown>}
                {busy && phase && <Working phase={phase} />}
                <div ref={bottom} />
              </div>
            )}
          </div>
          <div className="shrink-0 px-3 pb-2 pt-2">
            {notReady && chat.aiStatus && <div className="mb-2"><SetupState status={chat.aiStatus} what={AI_NAME} /></div>}
            {chat.saveError && <div role="alert" className="mb-2 text-[12px] text-[var(--err)]">This chat could not be saved: {chat.saveError}</div>}
            <Composer tables={tables} queries={queries} busy={busy} disabled={notReady || chat.loading} attached={attached} onAttached={setAttached} hasResults={hasResults}
              placeholder={notReady ? "Configure a model to chat" : "@ for objects, / for commands, ↑↓ for history"} handle={composer}
              onSend={(text) => { setView("chat"); submit(text, attached); }} onStop={chat.stop} />
            <p className="mt-1.5 text-center text-[11px] text-[var(--muted)]">Only use the agent with code and data you trust</p>
          </div>
        </>
      )}
      {helpOpen && (
        <Dialog title={`${AI_NAME} commands and shortcuts`} onClose={() => setHelpOpen(false)} width={520}>
          <h3 className="mb-1 font-semibold">Commands</h3>
          <dl className="space-y-1.5">
            {COMMANDS.map((c) => (
              <div key={c.name} className="flex gap-3">
                <dt className="mono w-[170px] shrink-0">/{c.name}{c.usage ? ` ${c.usage}` : ""}</dt>
                <dd className="text-[var(--muted)]">{c.description}</dd>
              </div>
            ))}
          </dl>
          <h3 className="mb-1 mt-4 font-semibold">Shortcuts</h3>
          <dl className="space-y-1.5">
            {SHORTCUTS.map(([k, d]) => (
              <div key={k} className="flex gap-3"><dt className="mono w-[170px] shrink-0">{k}</dt><dd className="text-[var(--muted)]">{d}</dd></div>
            ))}
          </dl>
          <p className="mt-4 text-[var(--muted)]">Type @ to mention a table or a saved query. Read-only queries ask for permission once per request. Statements that change data always ask.</p>
        </Dialog>
      )}
      {confirmDelete && (
        <ConfirmDialog title="Delete chat" action="Delete" danger onClose={() => setConfirmDelete(false)} onConfirm={() => void deleteOpenChat()}>
          Delete this chat? This cannot be undone.
        </ConfirmDialog>
      )}
    </aside>
  );
}
