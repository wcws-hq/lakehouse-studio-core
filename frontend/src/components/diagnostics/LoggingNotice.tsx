// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import Link from "next/link";
import { LOGGING_NOTICE } from "@/lib/diagnostics";
import { cx } from "@/components/shell/cx";

/** The one-line notice that activity and errors are logged, with a link to the page that lists exactly what is and is not recorded. */
export function LoggingNotice({ text = LOGGING_NOTICE, className }: { text?: string; className?: string }) {
  return (
    <p className={cx("leading-5", className)}>
      {text}{" "}
      <Link href="/logging-notice" className="whitespace-nowrap rounded-sm underline underline-offset-2 hover:text-[var(--text)]">What is logged</Link>
    </p>
  );
}
