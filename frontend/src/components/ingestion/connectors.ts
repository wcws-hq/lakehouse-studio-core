// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { Braces, Cloud, Database, FolderSync, HardDrive, Table2, FolderUp, type LucideIcon } from "lucide-react";
import type { Hue } from "@/components/shell";

export type Source = {
  id: string;
  title: string;
  text: string;
  href: string;
  icon: LucideIcon;
  hue: Hue;
  group: "files" | "connectors";
  /** For database connectors: the dialect the capabilities endpoint must report as installed. */
  dialect?: "postgresql" | "mysql" | "sqlite";
};

/** Every way to add data that the backend implements. The tiles on Add data and the source search both read this list. */
export const SOURCES: Source[] = [
  { id: "upload", title: "Create or modify table", group: "files", icon: Table2, hue: "emerald", href: "/ingestion/new/upload",
    text: "Upload tabular data files to create a new table or replace an existing one" },
  { id: "volume", title: "Upload files to a volume", group: "files", icon: FolderUp, hue: "cyan", href: "/ingestion/new/volume",
    text: "Store files of any format, such as PDFs, images and CSVs, in a catalog volume" },
  { id: "folder", title: "Watch a folder", group: "files", icon: FolderSync, hue: "violet", href: "/ingestion/new/folder",
    text: "Load files from a folder on this machine. New and changed files are picked up on a schedule" },
  { id: "s3", title: "Amazon S3", group: "connectors", icon: Cloud, hue: "amber", href: "/ingestion/new/cloud", text: "Files in a bucket or any S3 compatible store" },
  { id: "postgresql", title: "PostgreSQL", group: "connectors", icon: Database, hue: "blue", href: "/ingestion/new/database?dialect=postgresql", dialect: "postgresql", text: "Tables, in full or by cursor column" },
  { id: "mysql", title: "MySQL", group: "connectors", icon: Database, hue: "cyan", href: "/ingestion/new/database?dialect=mysql", dialect: "mysql", text: "Tables, in full or by cursor column" },
  { id: "sqlite", title: "SQLite", group: "connectors", icon: HardDrive, hue: "violet", href: "/ingestion/new/database?dialect=sqlite", dialect: "sqlite", text: "Tables from a database file" },
  { id: "rest", title: "REST API", group: "connectors", icon: Braces, hue: "rose", href: "/ingestion/new/rest", text: "JSON endpoints with authentication and pagination" },
];
