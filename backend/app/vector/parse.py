# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Document text extraction: docling (in a subprocess) for PDF, DOCX, HTML and Markdown; plain read for TXT."""
import asyncio
import os
import sys
import re
import tempfile
from pathlib import Path

DOCLING_SUFFIXES = {".pdf", ".docx", ".html", ".htm", ".md", ".markdown", ".pptx"}
TEXT_SUFFIXES = {".txt", ".text", ".csv", ".log"}
SUPPORTED = sorted(DOCLING_SUFFIXES | TEXT_SUFFIXES)
PARSE_TIMEOUT = 900


class ParseError(Exception):
    """The file could not be converted to text; the message is user-facing."""


async def to_markdown(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in TEXT_SUFFIXES:
        return await asyncio.to_thread(path.read_text, encoding="utf-8", errors="replace")
    if suffix not in DOCLING_SUFFIXES:
        raise ParseError(f"Unsupported file type '{suffix}'. Supported: {', '.join(SUPPORTED)}")
    with tempfile.TemporaryDirectory(prefix="parse-") as tmp:
        out = Path(tmp) / "out.md"
        env = {**os.environ, "TOKENIZERS_PARALLELISM": "false", "HF_HUB_DISABLE_PROGRESS_BARS": "1"}
        proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "app.vector.parse_worker", str(path), str(out), env=env,
                                                    cwd=str(Path(__file__).resolve().parents[2]), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        try:
            log, _ = await asyncio.wait_for(proc.communicate(), PARSE_TIMEOUT)
        except asyncio.TimeoutError:
            raise ParseError(f"Parsing took longer than {PARSE_TIMEOUT // 60} minutes") from None
        finally:
            if proc.returncode is None:  # timeout or the API shutting down: never leave a docling process behind
                proc.kill()
                await proc.wait()
        if proc.returncode != 0 or not out.exists():
            lines = [ln.strip() for ln in log.decode(errors="replace").splitlines() if ln.strip()]
            reason = lines[-1].rsplit("Exception: ", 1)[-1].split("Error: ", 1)[-1].split("Errors: ", 1)[-1] if lines else f"the converter exited with code {proc.returncode}"
            raise ParseError(f"This file could not be read ({re.split(r' ?\b[0-9a-f]{32,}\b', reason)[0].rstrip(': ')[:300]})")
        return await asyncio.to_thread(out.read_text, encoding="utf-8")
