// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import GatewayPage from "@/components/ai/gateway/GatewayPage";

export default function AiGateway() {
  return <Suspense><GatewayPage /></Suspense>;
}
