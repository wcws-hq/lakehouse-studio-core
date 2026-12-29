// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import StepPage from "@/components/onboarding/StepPage";

export default async function Page({ params }: { params: Promise<{ step: string }> }) {
  const { step } = await params;
  return <StepPage id={decodeURIComponent(step)} />;
}
