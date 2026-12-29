// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { EnvColor } from "@/components/env/types";

/** One workspace the signed-in person can open, from GET /api/auth/workspaces. */
export type PickerWorkspace = {
  slug: string;
  name: string;
  description: string;
  color: EnvColor;
  status: string;
  suspended: boolean;
  protected: boolean;
  roles: string[];
  last_visited_at: string | null;
  is_default: boolean;
  is_current: boolean;
};

export type PickerData = {
  items: PickerWorkspace[];
  default_slug: string | null;
  current_slug: string | null;
  needs_choice: boolean;
  /** False when there is no launcher or environments: nothing to choose, so the picker just continues. */
  managed: boolean;
  account_admin: boolean;
  contacts: { display_name: string; username: string }[];
  support_contact: string;
};
