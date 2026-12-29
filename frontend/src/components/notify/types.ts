// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export interface AppNotification {
  id: number;
  event: string;
  title: string;
  body: string;
  url: string | null;
  created_at: number;
  read_at: number | null;
}

export interface NotificationList {
  items: AppNotification[];
  unread: number;
  next_page_token?: string;
}

export interface NotifyEvent { id: string; label: string; description: string }
export interface NotifyChannel { id: string; label: string }
export type Prefs = Record<string, string[]>;

export interface NotifySettings {
  email: string;
  prefs: Prefs;
  events: NotifyEvent[];
  channels: NotifyChannel[];
  mail_server: { configured: boolean; masked: string | null };
  destinations: number;
  subscriptions: number;
}

export interface TestResult { channel: string; target: string; ok: boolean; error?: string | null }

export interface DeliveryRow {
  id: number;
  ts: number;
  event: string;
  title: string;
  channel: string;
  target: string;
  ok: boolean;
  error: string | null;
}

export interface AppriseDestination {
  id: string;
  name: string;
  service: string;
  masked: string;
  created_at: number;
  last_status: "ok" | "failed" | null;
  last_attempt_at: number | null;
  last_error: string | null;
}

export interface PushSubscriptionRow {
  id: number | string;
  host: string;
  user_agent: string | null;
  created_at: number;
  last_status: string | null;
  last_error: string | null;
  last_attempt_at: number | null;
  endpoint: string;
}

/** A notification as the live stream delivers it: the stored row plus its severity and the user's unread count. */
export interface StreamedNotification extends AppNotification {
  kind: string;
  unread: number;
}
