// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import dynamic from "next/dynamic";
import { Skeleton } from "@/components/shell";

/** The expression editor. Monaco needs the browser, so it loads on the client only. */
export const ExpressionEditor = dynamic(() => import("./ExpressionEditorImpl"), { ssr: false, loading: () => <Skeleton className="h-8 w-full" /> });
export type { ExpressionEditorProps, ExpressionProblem } from "./ExpressionEditorImpl";
