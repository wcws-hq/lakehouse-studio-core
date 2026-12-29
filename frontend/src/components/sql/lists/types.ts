// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { Alert as BaseAlert, Evaluation as BaseEvaluation, SavedQuery } from "../types";

export type ListedQuery = SavedQuery & { tags: string[]; usage: number };
export type QueryListing = { items: ListedQuery[]; owners: string[]; tags: string[] };

export type Frequency = "once" | "always" | "interval";
export type Alert = BaseAlert & {
  favorite: boolean;
  notify_frequency: Frequency;
  destination_ids: string[];
  query_statement: string | null;
  /** The caller's level on the alert, as in Databricks: CAN_RUN sees, runs and subscribes; CAN_MANAGE also edits, shares and deletes. */
  my_level: "CAN_RUN" | "CAN_MANAGE";
};
/** `sending` is true while the notification of this evaluation is still being delivered (or retried). */
export type Evaluation = BaseEvaluation & { notified: string[]; failed: string[]; sending: boolean };

export type WorkspaceDestination = {
  id: string; name: string; service: string; masked: string;
  last_status: string | null; last_attempt_at: string | null; last_error: string | null;
};

export type HistoryFacets = { engines: string[]; sources: string[]; users: string[]; statement_types: string[] };
