// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import ProviderDetail from "@/components/marketplace/ProviderDetail";

export default async function ProviderDetailsPage({ params }: { params: Promise<{ id: string }> }) {
  return <ProviderDetail id={(await params).id} />;
}
