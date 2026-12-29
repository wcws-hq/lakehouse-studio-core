// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useCallback, useEffect, useState } from "react";
import { api } from "@/app/lib";

export type AccountMe = { account_name: string; is_account_admin: boolean; is_owner: boolean; username: string; display_name: string };

/** Who is using the console and whether they administer the account. `reload` asks again after a failure. */
export function useAccountMe(): { me: AccountMe | null; error: string | null; reload: () => void } {
  const [state, setState] = useState<{ me: AccountMe | null; error: string | null }>({ me: null, error: null });
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let live = true;
    api<AccountMe>("/api/account/me").then((me) => { if (live) setState({ me, error: null }); },
      (e: unknown) => { if (live) setState({ me: null, error: e instanceof Error ? e.message : String(e) }); });
    return () => { live = false; };
  }, [tick]);
  const reload = useCallback(() => { setState({ me: null, error: null }); setTick((t) => t + 1); }, []);
  return { ...state, reload };
}
