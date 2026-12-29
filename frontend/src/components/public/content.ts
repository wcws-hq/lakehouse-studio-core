// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import {
  AppWindow, Bot, Boxes, Braces, Building2, CloudCog, Database, DatabaseZap, FileScan, Fingerprint, FlaskConical, GitBranch, GitCompareArrows, GraduationCap, Hammer,
  HardDriveDownload, KeyRound, Layers, LayoutDashboard, Network, ScanSearch, ScrollText, ShieldCheck, Sparkles, SquareTerminal, Store, Terminal, TriangleAlert, Users, Waypoints, Workflow,
  type LucideIcon,
} from "lucide-react";

/**
 * Every claim on the landing page is written from the docs in docs/*.md and checked against the code (see the notes next to each block).
 * Nothing here may describe something that is not built: when a feature changes, change the sentence with it.
 */

export const NAV_LINKS = [
  { label: "Features", href: "#features" },
  { label: "Security", href: "#security" },
  { label: "How it works", href: "#how-it-works" },
] as const;

/**
 * Facts, each one counted in the repository:
 *  - 22: `PROVIDERS` in backend/app/ai/providers.py.
 *  - 5: engines in docs/concepts.md (DuckDB, PostgreSQL, Spark, chDB, Unity Catalog OSS), one module each under backend/app/engines.
 *  - 6: functions in docs/docintel-sql.md (ai_parse_document, ai_parse_document_text, ai_extract, ai_classify, ai_decide, ai_generate).
 *  - 4: built-in templates in docs/ai-governance.md (Open, Internal, Confidential, Regulated).
 */
export const STATS = [
  { value: 22, label: "AI model providers", detail: "OpenAI, Anthropic, Ollama, vLLM and 18 more behind one gateway" },
  { value: 5, label: "SQL engines", detail: "DuckDB, PostgreSQL, Spark, chDB and Unity Catalog" },
  { value: 6, label: "SQL functions for documents", detail: "Parse, extract, classify and decide from a query" },
  { value: 4, label: "AI governance templates", detail: "Open, Internal, Confidential and Regulated" },
] as const;

export type Tile = { title: string; body: string; icon: LucideIcon };
export type FeatureSection = {
  id: string;
  eyebrow: string;
  title: string;
  lede: string;
  tiles: readonly Tile[];
  /** Which illustration sits beside the heading. */
  mock?: "lineage" | "vyx";
};

export const FEATURE_SECTIONS: readonly FeatureSection[] = [
  {
    id: "work",
    eyebrow: "Work with data",
    title: "Write it, chart it, schedule it.",
    lede: "SQL, Python and dbt in one workspace, with dashboards built from the same SQL.",
    tiles: [
      { title: "SQL editor and notebooks", icon: SquareTerminal, body: "Write SQL with autocomplete, parameters, charts and saved versions. Notebooks mix SQL, Python and markdown, and each person gets a private Python process." },
      { title: "Dashboards and alerts", icon: LayoutDashboard, body: "Build dashboards from SQL datasets, publish them and refresh them on a schedule. Alerts run a query on a schedule and notify people when a condition holds." },
      { title: "dbt Core projects", icon: Hammer, body: "Run dbt Core from the app with live logs, run history and generated documentation. Models show up in lineage and can run as a job task." },
      { title: "Visual Data Prep", icon: Workflow, body: "Build data pipelines on a canvas, preview every step and save the result as a table, a view or a dbt model." },
    ],
  },
  {
    id: "catalog",
    eyebrow: "Catalog and lineage",
    title: "Know what you have and where it came from.",
    lede: "Browse every table, follow it to its sources and to everything that reads it, and share it when you decide to.",
    mock: "lineage",
    tiles: [
      { title: "Catalog and Delta tables", icon: Database, body: "Browse catalogs, schemas, tables and volumes. Delta tables keep their versions, so you can read an earlier one with VERSION AS OF or a timestamp." },
      { title: "Unity Catalog and shared metastores", icon: Layers, body: "Run the open source Unity Catalog server and attach several workspaces to one metastore. They then see the same catalogs, tables and permissions." },
      { title: "Lineage and knowledge graph", icon: GitBranch, body: "Lineage follows a table, down to its columns, up to its sources and down to what reads it. The knowledge graph maps the whole workspace and adds a business glossary and impact analysis." },
      { title: "Delta Sharing and marketplace", icon: Store, body: "Share Delta tables through an open Delta Sharing server, to recipients you create. The marketplace lists open datasets shared the same way." },
    ],
  },
  {
    id: "pipelines",
    eyebrow: "Pipelines and compute",
    title: "Load it, run it, promote it.",
    lede: "Bring data in, run work on a schedule and move it from development to production with a preview.",
    tiles: [
      { title: "Ingestion", icon: DatabaseZap, body: "Load files, folders, S3 compatible buckets, Google Cloud Storage, Azure storage, databases and REST APIs into tables. Incremental state means data that was already read is not read again." },
      { title: "Jobs and pipelines with retries", icon: Waypoints, body: "A job is a graph of tasks: notebooks, Python, SQL, dbt, shell commands, other jobs and conditions. Failed tasks retry with backoff and jitter, and every attempt is on record." },
      { title: "Environments and promotion", icon: GitCompareArrows, body: "Keep Development, Staging and Production as isolated environments. Promote queries, notebooks, jobs and more between them with a preview and a rollback." },
      { title: "Serverless and cloud compute", icon: CloudCog, body: "Connect cloud accounts and SSH hosts, launch instances and run work on serverless workers that start when work arrives and scale to zero when idle." },
    ],
  },
  {
    id: "quality",
    eyebrow: "Data quality",
    title: "Find out before your readers do.",
    lede: "Checks, monitors and contracts watch your tables, and personal data is found before it spreads.",
    tiles: [
      { title: "Data quality checks", icon: ShieldCheck, body: "Expectation suites run on demand, on a schedule or as a gate in a job. A failing suite stops the tasks that depend on it." },
      { title: "Anomaly detection", icon: TriangleAlert, body: "Monitors collect table metrics on a schedule and flag points that look unusual against the table's own trusted history." },
      { title: "PII scanning and erasure", icon: ScanSearch, body: "Scan text columns for personal data. Erase a data subject from the tables that hold them and keep a certificate you can verify later." },
      { title: "Data contracts", icon: Braces, body: "A contract states a table's columns, expectations and freshness promise. Drift is sorted into breaking and non-breaking, and a CI check can stop a deploy before it breaks readers." },
    ],
  },
  {
    id: "ai",
    eyebrow: "Vyx and AI",
    title: "An assistant that works inside your permissions.",
    lede: "Vyx answers questions about your data and fixes its own SQL. Every model it uses is one you connected.",
    mock: "vyx",
    tiles: [
      { title: "Vyx assistant", icon: Sparkles, body: "Ask in plain language and Vyx writes the SQL, asks before it runs anything, and runs it as you, so row filters and column masks still apply. A failed query is repaired automatically up to a limit, and your chat history is kept encrypted for you." },
      { title: "Agents, MCP and skills", icon: Bot, body: "Build agents with tools, skills and MCP servers, evaluate them and deploy them. Lakehouse Studio is also an MCP server, and a client can do only what its token owner could do." },
      { title: "AI Search", icon: ScanSearch, body: "Create vector indexes over your tables and documents for agents, MCP and retrieval." },
      { title: "AI Gateway", icon: Network, body: "One gateway for 22 providers, from hosted services to Ollama, vLLM and LM Studio on your own hardware. Routes send each feature to a model, with weights and fallbacks." },
    ],
  },
  {
    id: "ml",
    eyebrow: "Machine learning and documents",
    title: "From experiment to endpoint to document.",
    lede: "Track the work, serve it, and turn files into checked data.",
    tiles: [
      { title: "MLflow experiments", icon: FlaskConical, body: "Track runs, compare models and inspect agent traces logged with MLflow." },
      { title: "Models and serving", icon: Boxes, body: "Register models and put them behind serving endpoints that you manage from the same place." },
      { title: "Feature Store", icon: Layers, body: "Manage feature views with Feast and serve features to your models." },
      { title: "Document Intelligence", icon: FileScan, body: "Parse files, extract the fields you define, classify them and decide what happens next with a policy. Every result has a confidence and a citation, goes to a review queue when a policy says so, and lands in a table. The same steps are SQL functions." },
    ],
  },
  {
    id: "build",
    eyebrow: "Databases, apps and tools",
    title: "The rest of the workbench.",
    lede: "A real PostgreSQL server, apps next to your data, a terminal client and a place to learn.",
    tiles: [
      { title: "Managed PostgreSQL", icon: Database, body: "A managed PostgreSQL server with extensions, a REST Data API, backups with point-in-time recovery and a pooled connection endpoint." },
      { title: "Apps hosting", icon: AppWindow, body: "Run Streamlit, FastAPI and Flask apps next to your data." },
      { title: "SDK and CLI", icon: Terminal, body: "The lakehouse command and a Python SDK cover queries, exports, jobs, dbt, tokens and roles, for scripts and CI." },
      { title: "Learn and Help", icon: GraduationCap, body: "Short hands-on courses, guided demos and product tours run on a sample warehouse, and the Help center ships with the app." },
    ],
  },
];

export const SECURITY_TILES: readonly Tile[] = [
  { title: "Account console", icon: Building2, body: "Manage workspaces, shared metastores, people, usage and account-wide policies above the workspaces." },
  { title: "Roles and access reviews", icon: Users, body: "Built-in roles, presets and custom roles with a version history. A report lists who holds what, how, and when it was last used." },
  { title: "SAML and OpenID Connect", icon: KeyRound, body: "Single sign-on with your identity provider, including Okta, Microsoft Entra ID, Google Workspace and Keycloak." },
  { title: "MFA and passkeys", icon: Fingerprint, body: "Authenticator apps, passkeys and single-use recovery codes. An account policy can require a second factor." },
  { title: "Token scopes", icon: Braces, body: "API tokens carry scopes and never exceed what their owner may do." },
  { title: "Row filters and column masks", icon: ShieldCheck, body: "Governance policies are enforced by rewriting every SQL statement, so they apply in the editor, in jobs and in Vyx." },
  { title: "AI encryption and governance templates", icon: Sparkles, body: "Vyx chats, runs and traces are encrypted at rest per person. Templates decide which models may answer, what may enter a prompt and what Vyx may do." },
  { title: "Audit", icon: ScrollText, body: "Every change and denial is written to an audit log that account admins read." },
  { title: "Backups and operations", icon: HardDriveDownload, body: "Documented backup and restore, an Operations page for health, and Managed PostgreSQL backups with point-in-time recovery." },
];

export const TRUST_POINTS = [
  { title: "It runs on your servers", body: "Lakehouse Studio is installed by your team. Its data lives in a directory you control." },
  { title: "Vyx only uses models you connect", body: "Vyx talks only to the models you add. Mark each model as local or external, and a governance template can keep prompts on your network." },
  { title: "Honest about limits", body: "The security guide lists residual risks plainly, such as who can read keys and what a code runner can reach." },
] as const;

export const STEPS = [
  { title: "Request access", body: "Tell us who you are and what you want to do. No account is created yet." },
  { title: "An administrator approves and invites you", body: "A person in your organization reviews the request. If it fits, you get an invitation." },
  { title: "Sign in and work on your own servers", body: "Use your password, a passkey or single sign-on, and open the workspace your team hosts." },
] as const;

/** Each name is a dependency of the product: backend/pyproject.toml, frontend/package.json or a program the docs name (PostgreSQL, Spark, Delta Lake). */
export const OPEN_SOURCE = [
  "DuckDB", "dbt Core", "Delta Lake", "MLflow", "PostgreSQL", "Apache Arrow", "Apache Spark", "LiteLLM", "Docling", "FastAPI", "Next.js", "React", "Apache ECharts",
  "Monaco Editor", "React Flow", "Great Expectations", "Presidio", "Feast", "LanceDB",
] as const;

export const FAQ = [
  { q: "Who is Forewarden?", a: "Forewarden is the company behind Lakehouse Studio. Lakehouse Studio is a workspace for SQL, notebooks, dbt, jobs, dashboards and AI assistance on top of your own data." },
  { q: "Can I sign up myself?", a: "No. Access is by invitation. When you request access, the administrators of the installation read your request. If it fits, an administrator approves it and you receive an invitation." },
  { q: "What happens to the details I send?", a: "They are stored to review your request and kept for a limited time, then removed." },
  { q: "Where does Lakehouse Studio run?", a: "On servers your organization controls. It uses open source parts, and its data stays in a directory you choose." },
  { q: "Does Vyx send my data to someone else?", a: "Only to the model you connect. A model on your own network stays on your network. A hosted model receives the question, table and column names and masked sample rows, and a governance template can restrict that." },
  { q: "What if requests are closed?", a: "Then your administrator has switched the form off. Contact them directly, or sign in if you already have an account." },
  { q: "Is Lakehouse Studio open source?", a: "Yes. Lakehouse Studio Core is available under the Apache License 2.0. You can self-host it for free without a license key. To join an existing workspace, ask its administrator for access." },
] as const;

/** Used by the structured data and the page metadata. */
export const SITE = {
  organization: "Forewarden",
  product: "Lakehouse Studio",
  title: "Lakehouse Studio by Forewarden: your data, on your terms, on your premises",
  description: "Lakehouse Studio is a self-hosted workspace for SQL, notebooks, dbt, jobs, dashboards and the Vyx AI assistant. It runs on your own servers. Request access.",
  tagline: "Your Data. On Your Terms. On Your Premises.",
} as const;
