// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { API, api } from "@/app/lib";
import { streamSse } from "../../sse";
import type { Chat, ChatContext, ChatSummary, ClassifyResult, PanelMessage, PanelSettings, TurnEvent, TurnMode } from "./types";
import type { ResultPayload } from "./logic";

export const KEY_READONLY = "lakehouse.vyx.panel.readonly";
export const KEY_ATTEMPTS = "lakehouse.vyx.panel.attempts";
const KEY_CHATS = "lakehouse.vyx.panel.chats";
export const KEY_CONNECT_DISMISSED = "lakehouse.vyx.panel.connectors-dismissed";
export const KEY_PROMPTS = "lakehouse.vyx.panel.prompts";

const CHATS = "/api/vyx/editor/chats";

/** A saved query the user @mentioned, resolved by the client. */
export type Reference = { name: string; text: string };

export type TurnBody = {
  mode: TurnMode;
  message: string;
  engine: string;
  schema_name: string | null;
  current_sql: string;
  last_result: ResultPayload | null;
  history: { role: "user" | "assistant"; content: string }[];
  attempts: { sql: string; error: string }[];
  mentions: string[];
  references: Reference[];
  model: string | null;
};

export function streamTurn(body: TurnBody, onEvent: (e: TurnEvent) => void, signal: AbortSignal) {
  return streamSse<TurnEvent>("/api/vyx/editor/turn", body, onEvent, signal);
}

export function classifySql(sql: string, engine: string, signal?: AbortSignal) {
  return api<ClassifyResult>("/api/vyx/editor/classify", { method: "POST", body: JSON.stringify({ sql, engine }), signal, quiet: true });
}

export async function listChats(q: string): Promise<ChatSummary[]> {
  const p = new URLSearchParams();
  if (q.trim()) p.set("q", q.trim());
  const r = await api<{ items: ChatSummary[] }>(`${CHATS}${p.size ? `?${p}` : ""}`);
  return r.items;
}

export const createChat = (context: ChatContext) => api<Chat>(CHATS, { method: "POST", body: JSON.stringify({ context }), quiet: true });
export const getChat = (id: string) => api<Chat>(`${CHATS}/${encodeURIComponent(id)}`);
export const deleteChat = (id: string) => api<unknown>(`${CHATS}/${encodeURIComponent(id)}`, { method: "DELETE" });
export const clearChats = () => api<unknown>(CHATS, { method: "DELETE" });

/** The most recent chat of a query, or null when it has none. */
export const latestChat = (queryId: string) => api<Chat | null>(`${CHATS}/latest?query_id=${encodeURIComponent(queryId)}`);

export const saveChat = (id: string, messages: PanelMessage[], settings: PanelSettings) =>
  api<Chat>(`${CHATS}/${encodeURIComponent(id)}`, { method: "PUT", body: JSON.stringify({ messages, settings }), quiet: true });

/** Last-chance save while the page unloads. Same request as saveChat but allowed to outlive the page. */
export function saveChatOnUnload(id: string, messages: PanelMessage[], settings: PanelSettings) {
  void fetch(`${API}${CHATS}/${encodeURIComponent(id)}`, { method: "PUT", keepalive: true, headers: { "content-type": "application/json" }, body: JSON.stringify({ messages, settings }) }).catch(() => undefined);
}

/** Remembered chat per saved query: key is the query id, value the chat id, or "" after the user started a new chat. */
export function readChatMap(): Record<string, string> {
  try { return JSON.parse(localStorage.getItem(KEY_CHATS) ?? "{}") as Record<string, string>; } catch { return {}; }
}

export function rememberChat(queryId: string, chatId: string) {
  try { localStorage.setItem(KEY_CHATS, JSON.stringify({ ...readChatMap(), [queryId]: chatId })); } catch { /* storage unavailable */ }
}

export function forgetChat(chatId: string) {
  const map = readChatMap();
  for (const k of Object.keys(map)) if (map[k] === chatId) map[k] = "";
  try { localStorage.setItem(KEY_CHATS, JSON.stringify(map)); } catch { /* storage unavailable */ }
}

export function forgetAllChats() {
  try { localStorage.removeItem(KEY_CHATS); } catch { /* storage unavailable */ }
}
