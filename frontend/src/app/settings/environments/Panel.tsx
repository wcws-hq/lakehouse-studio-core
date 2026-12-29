// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import { IconTile, cx, type Hue } from "@/components/shell";

/** Card for one group of fields: a tinted icon, a title and a short explanation above the content. `collapsed` shows the header only. */
export function Panel({ title, description, icon, hue = "blue", children, className, bodyClassName, action, collapsed }:
  { title: ReactNode; description?: ReactNode; icon?: ReactNode; hue?: Hue; children: ReactNode; className?: string; bodyClassName?: string; action?: ReactNode; collapsed?: boolean }) {
  return (
    <section className={cx("rounded-xl border border-[var(--line)] bg-[var(--bg)] shadow-[var(--shadow-card)]", className)}>
      <header className={cx("flex items-start gap-3 rounded-t-xl bg-[var(--surface-1)] px-5 py-3.5", collapsed ? "rounded-b-xl" : "border-b border-[var(--divider)]")}>
        {icon && <IconTile icon={icon} hue={hue} size="md" />}
        <div className="min-w-0 flex-1">
          <h3 className="text-[14px] font-semibold leading-5">{title}</h3>
          {description && <p className="text-[12px] leading-4 text-[var(--muted)]">{description}</p>}
        </div>
        {action}
      </header>
      {!collapsed && <div className={cx("px-5 py-4", bodyClassName)}>{children}</div>}
    </section>
  );
}
