// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { redirect } from "next/navigation";
import { GOV_BASE } from "@/components/ai-governance/types";

export default function Page() {
  redirect(`${GOV_BASE}/templates`);
}
