// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import type { ModelKind } from "../types";

export type SnippetFormat = "chat" | "stream" | "embeddings";
export type SnippetLang = "curl" | "python" | "javascript";

export const FORMATS: { value: SnippetFormat; label: string; kinds: ModelKind[] }[] = [
  { value: "chat", label: "Chat Completions", kinds: ["chat"] },
  { value: "stream", label: "Chat Completions (streaming)", kinds: ["chat"] },
  { value: "embeddings", label: "Embeddings", kinds: ["embedding"] },
];

const KEY = "LAKEHOUSE_API_KEY";

/** Runnable client code for the OpenAI-compatible gateway. `baseUrl` already ends in /v1. */
export function snippet(lang: SnippetLang, format: SnippetFormat, baseUrl: string, model: string): string {
  const embed = format === "embeddings";
  const stream = format === "stream";
  const path = embed ? "embeddings" : "chat/completions";

  if (lang === "curl") {
    const body = embed
      ? `{\n    "model": "${model}",\n    "input": "Lakehouse Studio serves every model through one endpoint."\n  }`
      : `{\n    "model": "${model}",\n    "max_tokens": 256,${stream ? '\n    "stream": true,' : ""}\n    "messages": [\n      {"role": "user", "content": "Hello!"},\n      {"role": "assistant", "content": "Hello! How can I assist you today?"},\n      {"role": "user", "content": "What is a lakehouse?"}\n    ]\n  }`;
    return `curl ${stream ? "-N " : ""}${baseUrl}/${path} \\\n  -H "Content-Type: application/json" \\\n  -H "Authorization: Bearer $${KEY}" \\\n  -d '${body}'`;
  }

  if (lang === "python") {
    const head = `from openai import OpenAI\nimport os\n\nclient = OpenAI(\n    api_key=os.environ["${KEY}"],\n    base_url="${baseUrl}",\n)\n\n`;
    if (embed) {
      return `${head}response = client.embeddings.create(\n    model="${model}",\n    input="Lakehouse Studio serves every model through one endpoint.",\n)\nprint(len(response.data[0].embedding))`;
    }
    const messages = `    messages=[\n        {"role": "user", "content": "Hello!"},\n        {"role": "assistant", "content": "Hello! How can I assist you today?"},\n        {"role": "user", "content": "What is a lakehouse?"},\n    ],\n`;
    if (stream) {
      return `${head}stream = client.chat.completions.create(\n    model="${model}",\n    max_tokens=256,\n    stream=True,\n${messages})\nfor chunk in stream:\n    print(chunk.choices[0].delta.content or "", end="")`;
    }
    return `${head}response = client.chat.completions.create(\n    model="${model}",\n    max_tokens=256,\n${messages})\nprint(response.choices[0].message.content)`;
  }

  const head = `import OpenAI from "openai";\n\nconst client = new OpenAI({\n  apiKey: process.env.${KEY},\n  baseURL: "${baseUrl}",\n});\n\n`;
  if (embed) {
    return `${head}const response = await client.embeddings.create({\n  model: "${model}",\n  input: "Lakehouse Studio serves every model through one endpoint.",\n});\nconsole.log(response.data[0].embedding.length);`;
  }
  const messages = `  messages: [\n    { role: "user", content: "Hello!" },\n    { role: "assistant", content: "Hello! How can I assist you today?" },\n    { role: "user", content: "What is a lakehouse?" },\n  ],\n`;
  if (stream) {
    return `${head}const stream = await client.chat.completions.create({\n  model: "${model}",\n  max_tokens: 256,\n  stream: true,\n${messages}});\nfor await (const chunk of stream) {\n  process.stdout.write(chunk.choices[0]?.delta?.content ?? "");\n}`;
  }
  return `${head}const response = await client.chat.completions.create({\n  model: "${model}",\n  max_tokens: 256,\n${messages}});\nconsole.log(response.choices[0].message.content);`;
}
