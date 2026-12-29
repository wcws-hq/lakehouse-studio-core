// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useEffect } from "react";
import { usePathname } from "next/navigation";
import { routeTitle } from "@/components/nav";

const BASE = "Lakehouse Studio";

/**
 * Names the browser tab and the history entry after the page ("Catalog | Lakehouse Studio"), as the reference does.
 * Next writes the layout's plain title after every navigation, so the name is put back whenever that happens. A page
 * with a title of its own (a metadata export, or a title set in an effect) is left alone.
 */
export function RouteTitle() {
  const path = usePathname();
  useEffect(() => {
    const name = routeTitle(path);
    if (!name) return;
    const mine = `${name} | ${BASE}`;
    const apply = () => {
      if (document.title !== BASE) return; // already named, or a page with a title of its own
      document.title = mine;
    };
    apply();
    const watch = new MutationObserver(apply);
    watch.observe(document.head, { childList: true, characterData: true, subtree: true });
    return () => { watch.disconnect(); if (document.title === mine) document.title = BASE; };
  }, [path]);
  return null;
}
