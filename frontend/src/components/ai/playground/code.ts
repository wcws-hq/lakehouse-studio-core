// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { BuiltinTool, PanelConfig, PMessage } from "./types";

export type CodeLang = "curl" | "python" | "javascript";
export const KEY_ENV = "LAKEHOUSE_API_KEY";

type Json = Record<string, unknown>;

/** The chat-completions request for one panel: its system prompt and settings, its messages so far, and `draft` as the next user message when given. */
export function requestBody(panel: PanelConfig, messages: PMessage[], draft: string, builtins: BuiltinTool[]): Json {
  const chat: Json[] = [];
  if (panel.system_prompt.trim()) chat.push({ role: "system", content: panel.system_prompt });
  for (const m of messages) {
    if (m.role === "user") chat.push({ role: "user", content: m.content });
    else if (m.role === "tool") chat.push({ role: "tool", tool_call_id: m.tool_call_id, content: m.content });
    else if (m.tool_calls) chat.push({ role: "assistant", content: m.content || null, tool_calls: m.tool_calls });
    else if (m.content) chat.push({ role: "assistant", content: m.content });
  }
  if (draft.trim()) chat.push({ role: "user", content: draft });
  const body: Json = { model: panel.model, messages: chat, ...panel.params };
  if (panel.tools.length) {
    body.tools = panel.tools.map((t) => {
      const def = t.kind === "function" ? t.definition : builtins.find((b) => b.name === t.name);
      return { type: "function", function: def && { name: def.name, description: def.description, parameters: def.parameters } };
    });
  }
  return body;
}

function pyLiteral(v: unknown, level = 0): string {
  const pad = "    ".repeat(level + 1);
  const end = "    ".repeat(level);
  if (v === null || v === undefined) return "None";
  if (typeof v === "boolean") return v ? "True" : "False";
  if (typeof v === "number") return String(v);
  if (typeof v === "string") return JSON.stringify(v);
  if (Array.isArray(v)) return v.length ? `[\n${v.map((x) => pad + pyLiteral(x, level + 1)).join(",\n")},\n${end}]` : "[]";
  const entries = Object.entries(v as Json);
  return entries.length ? `{\n${entries.map(([k, x]) => `${pad}${JSON.stringify(k)}: ${pyLiteral(x, level + 1)}`).join(",\n")},\n${end}}` : "{}";
}

function curlCode(baseUrl: string, body: Json): string {
  const json = JSON.stringify(body, null, 2).replace(/'/g, `'\\''`);
  return `curl ${baseUrl}/chat/completions \\\n  -X POST \\\n  -H "Authorization: Bearer $${KEY_ENV}" \\\n  -H "Content-Type: application/json" \\\n  -d '${json}'`;
}

// top_k is not a field of the OpenAI client's method, so it travels in extra_body
function pythonCode(baseUrl: string, body: Json): string {
  const { model, messages, top_k: topK, ...rest } = body;
  const lines = [
    "import os",
    "from openai import OpenAI",
    "",
    `client = OpenAI(base_url=${JSON.stringify(baseUrl)}, api_key=os.environ[${JSON.stringify(KEY_ENV)}])`,
    "",
    "response = client.chat.completions.create(",
    `    model=${JSON.stringify(model)},`,
    `    messages=${pyLiteral(messages, 1)},`,
    ...Object.entries(rest).map(([k, v]) => `    ${k}=${pyLiteral(v, 1)},`),
    ...(topK !== undefined ? [`    extra_body={"top_k": ${topK}},`] : []),
    ")",
    "print(response.choices[0].message)",
  ];
  return lines.join("\n");
}

function javascriptCode(baseUrl: string, body: Json): string {
  const json = JSON.stringify(body, null, 2).replace(/\n/g, "\n  ");
  return [
    `const response = await fetch(${JSON.stringify(`${baseUrl}/chat/completions`)}, {`,
    `  method: "POST",`,
    `  headers: {`,
    `    Authorization: \`Bearer \${process.env.${KEY_ENV}}\`,`,
    `    "Content-Type": "application/json",`,
    `  },`,
    `  body: JSON.stringify(${json}),`,
    `});`,
    `const data = await response.json();`,
    `console.log(data.choices[0].message);`,
  ].join("\n");
}

export const GENERATORS: Record<CodeLang, (baseUrl: string, body: Json) => string> = { curl: curlCode, python: pythonCode, javascript: javascriptCode };
