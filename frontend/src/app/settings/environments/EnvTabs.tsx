// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Tabs } from "@/components/shell";

/** Route tabs shared by the environment list and the promotion page. */
export function EnvTabs({ active }: { active: "environments" | "promote" }) {
  return (
    <Tabs className="mb-6" value={active} tabs={[
      { value: "environments", label: "Environments", href: "/settings/environments" },
      { value: "promote", label: "Promotion", href: "/settings/environments/promote" },
    ]} />
  );
}
