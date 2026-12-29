// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { MetricPoint } from "../types";

export type Dataset = {
  name: string; digest: string; source_type: string; source: unknown; schema: unknown; profile: unknown; context: string | null;
};

type RegisteredVersion = { name: string; version: string; stage: string; aliases: string[]; creation_time: number | null; model_id: string | null };

export type LoggedModel = {
  model_id: string; name: string | null; creation_time: number | null; flavors: string[]; python_version: string | null; mlflow_version: string | null;
  signature: { inputs?: SchemaColumn[] | null; outputs?: SchemaColumn[] | null } | null; input_example: unknown;
  registered: Omit<RegisteredVersion, "model_id">[]; endpoints: { name: string }[];
};

export type SchemaColumn = { name?: string; type: string; required?: boolean; [key: string]: unknown };

export type RunExtras = { datasets: Dataset[]; models: LoggedModel[]; registered: RegisteredVersion[] };

export type History = Record<string, MetricPoint[]>;

export const SYSTEM_PREFIX = "system/";
