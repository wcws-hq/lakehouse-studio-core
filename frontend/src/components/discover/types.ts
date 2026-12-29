// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

export type AssetType = "table" | "view" | "column" | "dbt_model" | "notebook" | "query" | "dashboard" | "vyx" | "job" | "docintel_project" | "docintel_schema" | "docintel_taxonomy" | "docintel_policy";

type Certification = { by: string; note: string; at: number };
type DomainRef = { id: string; name: string; color: string; icon: string };

export type Asset = {
  asset_id: string;
  type: AssetType;
  name: string;
  fqn: string;
  schema: string | null;
  parent: string | null;
  owner: string | null;
  description: string;
  href: string;
  updated_at: number | null;
  last_opened: number | null;
  favorite: boolean;
  extra: Record<string, unknown>;
  q30: number;
  q7: number;
  last_used: number | null;
  tags: string[];
  base_tags: string[];
  extra_tags: string[];
  popularity: number;
  trending: number;
  certification: Certification | null;
  domain: DomainRef | null;
  reason?: string;
};

export type Domain = {
  id: string; name: string; subtitle: string; description: string; color: string; icon: string; tag: string | null;
  technical_contacts: string[]; business_contacts: string[]; created_by: string; created_at: number; asset_count: number;
};

export type SuggestedDomain = { key: string; name: string; subtitle: string; description: string; icon: string; color: string; keywords: string[]; asset_count: number };

type Count = { value: string; count: number };

export type Facets = {
  types: Count[];
  schemas: Count[];
  owners: Count[];
  domains: Count[];
  tags: Count[];
  certified: { yes: number; no: number };
  type_labels: Record<string, string>;
};

type IndexStatus = { indexed_at: number | null; errors: string[] };
export type SearchResult = { items: Asset[]; total: number; facets: Facets; index: IndexStatus };

export type SectionSelection = {
  mode: "query" | "manual";
  filters: { q?: string; type?: string; domain?: string; mine?: boolean; certified?: boolean; modified_days?: number; tag?: string };
  asset_ids: string[];
};

export type Section = {
  id: string;
  kind: "default" | "custom";
  key: string | null;
  title: string;
  subtitle: string;
  hidden: boolean;
  required: boolean;
  selection: SectionSelection | null;
};
export type Layout = { sections: Section[] };

export type HomeData = {
  stats: { assets: number; certified: number; domains: number };
  recommended: Asset[];
  trending: Asset[];
  popular: Asset[];
  certified: Asset[];
  domains: Domain[];
  suggested_domains: SuggestedDomain[];
  layout: Layout;
  custom: Record<string, Asset[]>;
  type_labels: Record<string, string>;
  index: IndexStatus;
};

export type AssetDetail = Asset & {
  usage: { queries_total: number; queries_30d: number; users: number; last_queried: number | null; daily: { day: string; count: number }[]; top_users: { user: string; count: number }[] };
  certification_log: { action: string; actor: string; note: string; ts: number }[];
  related: Asset[];
  columns?: Asset[];
  grants?: { principal: string; privilege: string }[];
  can_edit: boolean;
  edit_denied: string | null;
};
