# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Parsing never downloads anything. Models come from the install (or from an administrator who put them there); a missing one is reported, not fetched.

Hugging Face downloads are switched off with `HF_HUB_OFFLINE` in the worker environment. RapidOCR fetches a missing model by itself the first time a
language needs it, so that path is closed here. Kept free of other Document Intelligence imports: the conversion worker process uses it too.
"""


class ModelNotInstalled(RuntimeError):
    """A model the requested language or task needs is not on this machine."""


def forbid_downloads() -> None:
    """Makes RapidOCR raise `ModelNotInstalled` instead of downloading. Safe to call more than once."""
    try:
        from rapidocr.utils.download_file import DownloadFile
    except ImportError:
        return

    def refuse(cls: type, url: str, logger: object) -> None:
        raise ModelNotInstalled(f"The OCR model {url.rsplit('/', 1)[-1]} is not installed and downloads are turned off.")

    DownloadFile._make_http_request = classmethod(refuse)  # type: ignore[method-assign,assignment]
