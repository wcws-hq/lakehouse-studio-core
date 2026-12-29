// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { DEFAULT_RETRY, type RetryOptions, type RetryPolicy } from "@/components/retry/RetryPolicyEditor";
import type { JobRetry } from "./types";

/** What a job task retries with until the person changes it: at once, on any failure, not after a timeout (the Databricks defaults). */
export const JOB_RETRY: RetryPolicy = { ...DEFAULT_RETRY, initial_delay_seconds: 0, retry_on: "all", retry_on_timeout: false };

/** The editor's policy for a retry count and its options; `retry` null means the defaults. */
export function toPolicy(retries: number, retry: RetryOptions | null): RetryPolicy {
  return { ...JOB_RETRY, ...retry, max_attempts: retries + 1 };
}

/** Splits an editor policy back into the retry count and options the API stores. */
export function fromPolicy(p: RetryPolicy): { retries: number; retry: RetryOptions } {
  const { max_attempts, ...retry } = p;
  return { retries: max_attempts - 1, retry };
}

/** The editor's policy for a job default; the starting point when a job has none yet. */
export function jobDefaultPolicy(d: JobRetry | null): RetryPolicy {
  if (!d) return JOB_RETRY;
  const { retries, ...retry } = d;
  return toPolicy(retries, retry);
}

export function jobDefaultOf(p: RetryPolicy): JobRetry {
  const { retries, retry } = fromPolicy(p);
  return { retries, ...retry };
}
