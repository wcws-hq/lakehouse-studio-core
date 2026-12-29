// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import ListingDetail from "@/components/marketplace/ListingDetail";

export default async function ListingPage({ params }: { params: Promise<{ id: string }> }) {
  return <ListingDetail id={(await params).id} />;
}
