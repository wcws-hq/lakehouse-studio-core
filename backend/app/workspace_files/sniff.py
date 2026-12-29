# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""What a file is, judged from its name. The answers are hints for the screens and for the response headers; nothing here is a security decision
except `download_type`, which only ever returns a type a browser will not render as a page."""
import mimetypes
import os

# extension (lower case, with the dot) -> editor language. A name with no match is plain text when its bytes are text.
_LANGUAGES = {
    ".py": "python", ".pyi": "python", ".sql": "sql", ".json": "json", ".jsonl": "json", ".ipynb": "json", ".yaml": "yaml", ".yml": "yaml", ".md": "markdown",
    ".markdown": "markdown", ".csv": "csv", ".tsv": "csv", ".txt": "text", ".log": "text", ".sh": "shell", ".bash": "shell", ".js": "javascript", ".mjs": "javascript",
    ".ts": "typescript", ".toml": "toml", ".ini": "ini", ".cfg": "ini", ".conf": "ini", ".html": "html", ".htm": "html", ".xml": "xml", ".css": "css",
    ".r": "r", ".scala": "scala", ".java": "java", ".go": "go", ".rs": "rust", ".c": "c", ".h": "c", ".cpp": "cpp", ".rb": "ruby", ".dockerfile": "dockerfile",
}
_SPECIAL_NAMES = {"dockerfile": "dockerfile", "makefile": "makefile", ".gitignore": "text", ".env": "text", "requirements.txt": "text"}


def language_for(name: str) -> str | None:
    """The editor language the name suggests (python, json, markdown...); None when it suggests none."""
    low = name.lower()
    return _SPECIAL_NAMES.get(low) or _LANGUAGES.get(os.path.splitext(low)[1])


def mime_hint(name: str, text: bool) -> str:
    """The type the name suggests (text/csv, image/png...), shown as a hint. It is never sent as the Content-Type of a download (see `download_type`)."""
    guessed, _ = mimetypes.guess_type(name, strict=False)
    if guessed:
        return guessed
    return "text/plain" if text else "application/octet-stream"


def download_type(text: bool) -> str:
    """The Content-Type a download is sent with. Text is `text/plain` even when it is HTML or SVG, and everything else is a plain byte stream, so a browser never
    renders an uploaded file as a page from this origin."""
    return "text/plain; charset=utf-8" if text else "application/octet-stream"
