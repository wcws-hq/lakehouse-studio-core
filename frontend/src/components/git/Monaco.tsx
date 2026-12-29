// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import dynamic from "next/dynamic";
import { PaneSkeleton } from "./ui";

// Monaco needs the browser, so both views load on the client only.
const loading = () => <PaneSkeleton label="Loading editor" lines={8} />;

export const DiffView = dynamic(() => import("./MonacoViews").then((m) => m.DiffView), { ssr: false, loading });
export const CodeView = dynamic(() => import("./MonacoViews").then((m) => m.CodeView), { ssr: false, loading });
