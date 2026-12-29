// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ReactNode } from "react";

export default function HeroStage({ copy, card, floating }: { copy: ReactNode; card: ReactNode; floating: ReactNode }) {
  return (
    <section aria-labelledby="fw-hero-title" className="relative isolate overflow-hidden pb-20 pt-32 sm:pt-36 lg:pb-28 lg:pt-40">
      <div aria-hidden className="fw-hero-glow" />
      <div aria-hidden className="fw-hero-grid" />
      <div className="fw-wrap grid grid-cols-1 items-center gap-14 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.08fr)] lg:gap-10">
        <div>{copy}</div>
        <div className="relative pb-24 sm:pb-16 lg:pb-14">
          <div aria-hidden className="fw-card-halo" />
          <div className="fw-bezel relative">{card}</div>
          <div className="fw-float absolute -bottom-2 left-3 w-[min(320px,calc(100%-24px))] sm:left-[-18px] sm:-bottom-0 lg:left-[-34px]">{floating}</div>
        </div>
      </div>
    </section>
  );
}
