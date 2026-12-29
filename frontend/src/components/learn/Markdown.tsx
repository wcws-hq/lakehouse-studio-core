// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { ExternalLink } from "lucide-react";
import Link from "next/link";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { SAFE_MARKDOWN } from "@/components/ai/Markdown";
import "./learn.css";

/** A block of lesson text. The lessons are written in this repository; the shared image rule still applies so nothing is fetched on its own. */
export default function Markdown({ text }: { text: string }) {
  return (
    <div className="learn-md">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={{
        img: SAFE_MARKDOWN.img,
        a: ({ href, children }) => (href?.startsWith("/")
          ? <Link href={href}>{children}</Link>
          : <a href={href} target="_blank" rel="noopener noreferrer" className="inline-flex items-baseline gap-1">{children}<ExternalLink size={12} aria-hidden className="self-center" /></a>),
        table: ({ children }) => <div className="table-wrap"><table>{children}</table></div>,
      }}>
        {text}
      </ReactMarkdown>
    </div>
  );
}
