// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/** Levels whose plain wording says more than the name does. */
const KIND_LABEL: Record<string, Record<string, string>> = {
  "service-principal": { CAN_USE: "Can use (run jobs as it)", CAN_MANAGE: "Can manage" },
};

/** "CAN_MANAGE_STAGING_VERSIONS" -> "Can manage staging versions". A kind may word a level its own way. */
export const levelLabel = (level: string, kind?: string): string => {
  const own = kind ? KIND_LABEL[kind]?.[level] : undefined;
  if (own) return own;
  const s = level.toLowerCase().replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
};

/** What each object level lets a person do, in plain words. Every level includes the ones before it in the kind's list. */
const LEVEL_INFO: Record<string, string> = {
  CAN_VIEW: "See that it exists and open it read-only.",
  CAN_READ: "Read its contents.",
  CAN_RUN: "Run it and see the results.",
  CAN_MANAGE_RUN: "Run it, run it with other settings, cancel and repair runs and read their logs.",
  CAN_QUERY: "Send requests to it.",
  CAN_USE: "Use it in their own work.",
  CAN_MONITOR: "See its status, history and metrics.",
  CAN_REVIEW: "Work through items in it and record decisions.",
  CAN_EDIT: "Change its contents and settings.",
  CAN_MANAGE_STAGING_VERSIONS: "Move model versions between stages.",
  CAN_MANAGE: "Full control, including who else has access.",
};

/** Where a kind's levels mean more or less than the general wording above. */
const KIND_INFO: Record<string, Record<string, string>> = {
  secret: {
    CAN_READ: "See its name, description and version history. The value stays hidden.",
    CAN_USE: "Refer to it from jobs, notebooks and other work. The value is never shown.",
    CAN_MANAGE: "Change or delete it and decide who else has access.",
  },
  "serving-endpoint": {
    CAN_VIEW: "See the endpoint, its status, requests and metrics. Cannot send requests to it.",
    CAN_QUERY: "Send requests to it, in the Query dialog or through its invocation URL. A read-only role can hold this level. Cannot change it.",
    CAN_MANAGE: "Stop or delete it, read its logs and decide who else has access. Creating, starting, re-pointing or editing it also needs the code.execute permission, because it runs the model's code on the server: Can manage alone does not allow that.",
  },
  "registered-model": {
    CAN_EDIT: "Change its description, tags and aliases and register versions. Moving an alias that a serving endpoint follows also needs the code.execute permission, because it changes the code that endpoint runs.",
  },
  "gateway-endpoint": {
    CAN_VIEW: "See the endpoint in AI Gateway. Cannot send prompts to it.",
    CAN_QUERY: "Send prompts to it from the Playground, the Query dialog, agents and virtual keys. A read-only role can hold this level. Cannot change it.",
    CAN_MANAGE: "See its metrics and rate limits and decide who else has access. Changing the endpoint or its limits needs the admin.manage permission.",
  },
  notebook: { CAN_VIEW: "Open it read-only and comment on its cells. A read-only role can hold this level." },
  "vyx-space": { CAN_RUN: "Ask questions in the space. A read-only role can hold this level; its answers never change data." },
  job: {
    CAN_VIEW: "See the job and the status, timing and errors of its runs. Task settings, parameter values, logs and task output stay hidden.",
    CAN_MANAGE_RUN: "Run it, run it with other settings, cancel and repair runs, and read logs and task output. Task settings and parameter values stay hidden.",
    CAN_MANAGE: "See task settings and parameter values, change or delete the job and decide who else has access.",
  },
  dashboard: {
    CAN_VIEW: "Open the published dashboard, use its filters, refresh it and clone it.",
    CAN_RUN: "Run it and see its results. Databricks gives Can run the same access as Can view.",
    CAN_EDIT: "Edit the draft, publish it and manage its schedules.",
    CAN_MANAGE: "Delete the dashboard and decide who else has access.",
  },
  alert: {
    CAN_RUN: "See the alert and its history, run it now and subscribe to its notifications. Running it needs access to the query it checks.",
    CAN_MANAGE: "Edit the alert, delete it and decide who else has access.",
  },
  "docintel-project": {
    CAN_VIEW: "See the project, its documents, results and review items.",
    CAN_RUN: "Upload documents, process them, review items and start batches.",
    CAN_EDIT: "Change settings, configurations and evaluation sets, and delete documents.",
    CAN_MANAGE: "Delete the project and decide who else has access.",
  },
  "docintel-schema": { CAN_USE: "Use it for extraction.", CAN_EDIT: "Add versions and change it." },
  "service-principal": {
    CAN_USE: "Choose this service principal as the Run as of a job, so the job's runs execute as it. Cannot change it.",
    CAN_MANAGE: "Everything Can use allows, change the service principal and decide who else can use or manage it.",
  },
  "docintel-taxonomy": { CAN_USE: "Use it for classification.", CAN_EDIT: "Add versions, train it and change it." },
  "docintel-policy": { CAN_USE: "Use it for decisions.", CAN_EDIT: "Add versions and change it." },
  "docintel-queue": { CAN_REVIEW: "Work through the items in the queue and record decisions.", CAN_MANAGE: "Change or delete the queue and decide who else has access." },
  "ingestion-pipeline": {
    CAN_VIEW: "See the pipeline, its settings and its run history.",
    CAN_RUN: "Start and cancel runs. Scheduled runs keep running as the person who last saved the pipeline.",
    CAN_MANAGE: "Change, schedule, delete and share the pipeline.",
  },
};

export const levelInfo = (level: string, kind?: string): string => (kind && KIND_INFO[kind]?.[level]) || LEVEL_INFO[level] || "";
