// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import Link from "next/link";
import { API } from "@/app/lib";
import { CopyField, Panel } from "@/components/compute/ui";
import { Button, Tabs } from "@/components/shell";
import type { DataApiStatus } from "./types";

const PLACEHOLDER_TABLE = "your_table";
const SAMPLE_LIMIT = 10;
const LANGUAGES = [{ value: "curl", label: "curl" }, { value: "js", label: "JavaScript" }, { value: "python", label: "Python" }];

/** How to call the API from outside the browser: the proxy address and copyable examples that use a workspace API token. */
export default function Snippets({ status, example }: { status: DataApiStatus; example: string | null }) {
  const [lang, setLang] = useState("curl");
  const base = `${API}${status.base_path}`;
  const url = `${base}/${example ?? PLACEHOLDER_TABLE}`;
  const code: Record<string, string> = {
    curl: `curl '${url}?limit=${SAMPLE_LIMIT}' \\\n  -H "Authorization: Bearer $LAKEHOUSE_TOKEN"`,
    js: `const res = await fetch("${url}?limit=${SAMPLE_LIMIT}", {\n  headers: { Authorization: \`Bearer \${process.env.LAKEHOUSE_TOKEN}\` },\n});\nif (!res.ok) throw new Error(await res.text());\nconst rows = await res.json();`,
    python: `import os\nimport requests\n\nres = requests.get(\n    "${url}",\n    params={"limit": ${SAMPLE_LIMIT}},\n    headers={"Authorization": f"Bearer {os.environ['LAKEHOUSE_TOKEN']}"},\n    timeout=30,\n)\nres.raise_for_status()\nrows = res.json()`,
  };
  return (
    <Panel title="Call it from your code" description="Every request is signed in with a workspace API token and runs as the database role of the token's owner."
      actions={<Button href="/compute/postgres/data-api/explorer" size="sm">Open the API explorer</Button>}>
      <div className="flex flex-col gap-4">
        <CopyField label="Base address" noun="base address" value={base} />
        <div>
          <Tabs tabs={LANGUAGES} value={lang} onChange={setLang} />
          <div className="pt-3"><CopyField noun="example" value={code[lang]} multiline /></div>
        </div>
        <p className="text-[12px] text-[var(--muted)]">
          Make the token on <Link href="/settings/user/developer/access-tokens" className="text-[var(--link)] hover:underline">your access tokens page</Link> with the scope <em>Read through the Data API</em>, and
          <em> Write through the Data API</em> to insert, update or delete. Filters, ordering and paging work as in PostgREST, for example <span className="mono">?status=eq.paid&amp;order=id.desc&amp;limit=5</span>.
          Reads count towards the daily request quota.
        </p>
      </div>
    </Panel>
  );
}
