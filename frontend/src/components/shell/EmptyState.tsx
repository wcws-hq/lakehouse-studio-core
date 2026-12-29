// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";
import { EmptyArt, type EmptyArtKind } from "./EmptyArt";
import { cx } from "./cx";

/** Default empty-state drawing. `kind` picks the subject; the art follows the active theme. */
export function EmptyGlyph({ size = 64, kind = "list" }: { size?: number; kind?: EmptyArtKind }) {
  return <EmptyArt kind={kind} size={size} />;
}

/** Centered "nothing here" block: illustration, title, optional explanation and action. Texts must say what is true about the data. */
export function EmptyState({ icon, art, title, description, action, className, compact }: { icon?: ReactNode; art?: EmptyArtKind; title: ReactNode; description?: ReactNode; action?: ReactNode; className?: string; compact?: boolean }) {
  return (
    <div className={cx("flex flex-col items-center justify-center text-center", compact ? "gap-2 py-8" : "gap-3 py-16", className)}>
      {icon ?? <EmptyGlyph kind={art} size={compact ? 56 : 80} />}
      <div className="max-w-[460px]">
        <div className="text-[16px] font-semibold leading-6 text-[var(--text)]">{title}</div>
        {description && <div className="mt-1 text-[var(--muted)]">{description}</div>}
      </div>
      {action}
    </div>
  );
}
