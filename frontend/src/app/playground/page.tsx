// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import PlaygroundPage from "@/components/ai/PlaygroundPage";

export default function Playground() {
  return <Suspense fallback={null}><PlaygroundPage /></Suspense>;
}
