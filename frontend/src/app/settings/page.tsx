// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { redirect } from "next/navigation";

export default function SettingsIndex() {
  redirect("/settings/workspace/appearance");
}
