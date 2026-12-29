// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Suspense } from "react";
import WarehouseDetailPage from "@/components/compute/WarehouseDetailPage";

async function Detail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <WarehouseDetailPage id={id} />;
}

export default function Page({ params }: { params: Promise<{ id: string }> }) {
  return (
    <Suspense fallback={<div className="p-4"><span aria-hidden className="ls-skeleton block h-10 w-72" /></div>}>
      <Detail params={params} />
    </Suspense>
  );
}
