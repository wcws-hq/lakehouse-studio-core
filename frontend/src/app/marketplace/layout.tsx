// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import MarketplaceData from "@/components/marketplace/MarketplaceData";

export default function MarketplaceLayout({ children }: { children: React.ReactNode }) {
  return <MarketplaceData>{children}</MarketplaceData>;
}
