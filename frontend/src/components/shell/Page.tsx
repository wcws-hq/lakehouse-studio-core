// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import { Breadcrumb, type Crumb } from "./Breadcrumb";
import { IconTile, type Hue } from "./IconTile";
import { cx } from "./cx";

/** Standard page body: 16px padding. `maxWidth` centers narrow reading layouts (Home uses 940). */
export function Page({ children, className, maxWidth }: { children: ReactNode; className?: string; maxWidth?: number }) {
  return (
    <div className={cx("p-4", className)} style={maxWidth ? { maxWidth, margin: "0 auto" } : undefined}>{children}</div>
  );
}

/**
 * Title row: optional breadcrumb above, 22px semibold title, muted description, right-aligned actions,
 * and an optional tabs row below (pass a <Tabs/>). `icon` renders on a tinted tile in `iconHue` (blue by default).
 */
export function PageHeader({ title, description, actions, breadcrumb, tabs, icon, iconHue = "blue", className }:
  { title: ReactNode; description?: ReactNode; actions?: ReactNode; breadcrumb?: Crumb[]; tabs?: ReactNode; icon?: ReactNode; iconHue?: Hue; className?: string }) {
  return (
    <header className={cx("mb-4", className)}>
      {breadcrumb && <Breadcrumb items={breadcrumb} className="mb-2" />}
      <div className="flex flex-wrap items-start gap-3">
        {icon && <IconTile icon={icon} hue={iconHue} size="lg" glow />}
        <div className="min-w-0 flex-1 basis-48">
          <h1 className="truncate text-[22px] font-semibold leading-7 tracking-[-0.02em]">{title}</h1>
          {description && <p className="mt-1 text-[var(--muted)]">{description}</p>}
        </div>
        {actions && <div className="flex max-w-full shrink-0 flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {tabs && <div className="mt-4">{tabs}</div>}
    </header>
  );
}
