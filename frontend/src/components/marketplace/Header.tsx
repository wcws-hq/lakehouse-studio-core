// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import type { ReactNode } from "react";
import { BookOpen, Download, Store, Upload } from "lucide-react";
import { Button, Page, PageHeader, type Hue } from "@/components/shell";
import { FeedbackLink } from "@/components/ml/FeedbackLink";
import { HOME } from "./shared";

export const INSTALLED_HREF = "/marketplace/consumer/installed";
export const CONNECTED_HREF = "/marketplace/consumer/connected-providers";
export const PROVIDERS_HREF = "/marketplace/consumer/providers";
const CONSOLE_HREF = "/marketplace/provider/overview";

/** Title row of the marketplace home: the product, its protocol credit, and the links to the other marketplace pages. */
export function MarketHeader() {
  return (
    <PageHeader icon={<Store />} iconHue="violet" title="Marketplace"
      description="Open datasets and tables shared over Delta Sharing, copied into your warehouse."
      actions={(
        <>
          <FeedbackLink area="Marketplace" />
          <Button variant="ghost" href="/learn" icon={<BookOpen />}>Learn</Button>
          <Button href={INSTALLED_HREF} icon={<Download />}>My installs</Button>
          <Button href={CONSOLE_HREF} icon={<Upload />}>Provider console</Button>
        </>
      )} />
  );
}

/** Frame of every marketplace page below the home: breadcrumb from the marketplace, tinted icon, title, description, actions and tabs. */
export function PageFrame({ trail, title, description, icon, iconHue, actions, tabs, children }: {
  /** Pages between the marketplace and this one; the last item has no href and names the current page. */
  trail: { label: string; href?: string }[];
  title: ReactNode;
  description?: ReactNode;
  icon: ReactNode;
  iconHue?: Hue;
  actions?: ReactNode;
  tabs?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Page>
      <PageHeader breadcrumb={[{ label: "Marketplace", href: HOME }, ...trail]} icon={icon} iconHue={iconHue} title={title} description={description} actions={actions} tabs={tabs} />
      {children}
    </Page>
  );
}
