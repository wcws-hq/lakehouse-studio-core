// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { LineageMock, VyxMock } from "./Mocks";
import Reveal from "./Reveal";
import { FEATURE_SECTIONS, type FeatureSection, type Tile } from "./content";

export function EyebrowTag({ children }: { children: string }) {
  return <p className="inline-flex rounded-full border border-[var(--line-strong)] bg-[var(--surface-2)] px-3 py-1 text-[11px] font-medium uppercase leading-4 tracking-[0.18em] text-[var(--muted)]">{children}</p>;
}

export function FeatureTile({ tile }: { tile: Tile }) {
  const Icon = tile.icon;
  return (
    <div className="fw-tile">
      <span className="fw-tile-icon"><Icon size={20} strokeWidth={1.5} aria-hidden /></span>
      <h3 className="mt-5 text-[19px] font-semibold leading-snug tracking-[-0.02em] text-[var(--text)]">{tile.title}</h3>
      <p className="mt-2.5 text-[15px] leading-[1.65] text-[var(--muted)]">{tile.body}</p>
    </div>
  );
}

/** Column spans on a 12-column grid for two rows of two tiles; the pattern flips from one section to the next so the page keeps its rhythm. */
const SPANS = [["lg:col-span-7", "lg:col-span-5", "lg:col-span-5", "lg:col-span-7"], ["lg:col-span-5", "lg:col-span-7", "lg:col-span-7", "lg:col-span-5"]] as const;

function Section({ section, index }: { section: FeatureSection; index: number }) {
  const spans = SPANS[index % 2];
  const titleId = `fw-${section.id}-title`;
  return (
    <section aria-labelledby={titleId} className="py-20 md:py-28">
      <div className="fw-wrap">
        <div className={section.mock === "vyx" ? "grid grid-cols-1 items-center gap-12 lg:grid-cols-[minmax(0,6fr)_minmax(0,5fr)] lg:gap-16" : section.mock ? "grid grid-cols-1 items-center gap-12 lg:grid-cols-[minmax(0,5fr)_minmax(0,6fr)] lg:gap-16" : ""}>
          <Reveal className="max-w-[640px]">
            <EyebrowTag>{section.eyebrow}</EyebrowTag>
            <h2 id={titleId} className="mt-5 text-[34px] font-semibold leading-[1.1] tracking-[-0.04em] sm:text-[44px]">{section.title}</h2>
            <p className="mt-4 text-[17px] leading-[1.65] text-[var(--muted)]">{section.lede}</p>
          </Reveal>
          {section.mock && (
            <Reveal delay={120} className={section.mock === "vyx" ? "lg:order-first" : ""}>
              <div className="fw-bezel">{section.mock === "lineage" ? <LineageMock /> : <VyxMock />}</div>
            </Reveal>
          )}
        </div>
        <ul className="mt-12 grid list-none grid-cols-1 gap-4 p-0 md:grid-cols-2 lg:grid-cols-12 lg:gap-5">
          {section.tiles.map((tile, i) => (
            <li key={tile.title} className={spans[i]}>
              <Reveal delay={(i % 2) * 80} className="h-full"><FeatureTile tile={tile} /></Reveal>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

/** The seven themed feature sections. The security section follows separately. */
export default function Features() {
  return (
    <div id="features">
      {FEATURE_SECTIONS.map((section, i) => <Section key={section.id} section={section} index={i} />)}
    </div>
  );
}
