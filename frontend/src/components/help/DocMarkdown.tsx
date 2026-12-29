// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import Link from "next/link";
import { ExternalLink } from "lucide-react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import "../learn/learn.css";
import { SAFE_MARKDOWN } from "@/components/ai/Markdown";
import { anchorOf, textOf } from "./anchors";

function heading(Tag: "h1" | "h2" | "h3" | "h4"): NonNullable<Components["h1"]> {
  return function Heading({ children }) {
    const id = anchorOf(textOf(children));
    return (
      <Tag id={id} className="group scroll-mt-6">
        {children}
        {Tag !== "h1" && <a href={`#${id}`} aria-label="Link to this section" className="ml-2 text-[var(--faint)] no-underline opacity-0 hover:text-[var(--accent-text)] focus:opacity-100 group-hover:opacity-100">#</a>}
      </Tag>
    );
  };
}

const COMPONENTS: Components = {
  // The documents are written in this repository; the shared image rule still applies so nothing is fetched on its own.
  img: SAFE_MARKDOWN.img,
  h1: heading("h1"), h2: heading("h2"), h3: heading("h3"), h4: heading("h4"),
  a: ({ href, children }) => {
    if (href?.startsWith("/")) return <Link href={href}>{children}</Link>;
    if (href?.startsWith("#")) return <a href={href}>{children}</a>;
    return <a href={href} target="_blank" rel="noopener noreferrer" className="inline-flex items-baseline gap-1">{children}<ExternalLink size={12} aria-hidden className="self-center" /></a>;
  },
  table: ({ children }) => <div className="table-wrap"><table>{children}</table></div>,
};

/** Renders a document of docs/: learn.css typography, heading ids that match the outline, links to pages and other documents as app links. */
export function DocMarkdown({ markdown }: { markdown: string }) {
  return (
    <div className="learn-md learn-md-doc max-w-[820px]">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>{markdown}</ReactMarkdown>
    </div>
  );
}
