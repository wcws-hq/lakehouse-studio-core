# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Split text into overlapping chunks along paragraph and sentence boundaries, remembering the heading each chunk sits under."""
import re

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _pieces(block: str, size: int) -> list[str]:
    """A block that is too long becomes sentences, and sentences that are still too long are cut at word boundaries."""
    if len(block) <= size:
        return [block]
    out: list[str] = []
    for s in _SENTENCE.split(block):
        while len(s) > size:
            cut = s.rfind(" ", 0, size)
            cut = cut if cut > size // 2 else size
            out.append(s[:cut].strip())
            s = s[cut:].strip()
        if s:
            out.append(s)
    return out


def chunk_text(text: str, size: int = 800, overlap: int = 100) -> list[dict[str, str]]:
    """[{text, section}]; each chunk is at most about `size` characters and starts with the tail of the previous one."""
    overlap = min(overlap, size // 2)
    chunks: list[dict[str, str]] = []
    heading = ""
    buf = ""
    buf_heading = ""
    fresh = False  # buf holds text that is not yet in a chunk (not just the overlap carried from the previous one)

    def flush() -> None:
        nonlocal buf, fresh
        if fresh and buf.strip():
            chunks.append({"text": buf.strip(), "section": buf_heading})
        fresh = False
        tail = buf[-overlap:] if overlap else ""
        buf = tail[tail.find(" ") + 1:] if tail and " " in tail else tail

    for raw in re.split(r"\n\s*\n", text.replace("\r\n", "\n")):
        block = raw.strip()
        if not block:
            continue
        m = _HEADING.match(block.splitlines()[0])
        if m:
            heading = m.group(2).strip()
        for piece in _pieces(block, size):
            if buf and len(buf) + len(piece) + 2 > size:
                flush()
            if not buf:
                buf_heading = heading
            buf = f"{buf}\n\n{piece}" if buf else piece
            fresh = True
    flush()
    return chunks
