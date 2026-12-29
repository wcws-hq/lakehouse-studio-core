# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Sign-in page branding: what people see before they authenticate (product and organization name, accent, welcome text, legal links, logo).

The texts and colors are account settings (`stores/account.py`, validated there). The logo is an uploaded raster image that is decoded and
re-encoded as a PNG of at most 512 pixels on the longest side, so nothing the uploader embedded (scripts in an SVG, metadata, a second
format hidden in the same file) ever reaches a browser. SVG is not accepted.
"""
import hashlib
import io
import os
from typing import Any

from PIL import Image, UnidentifiedImageError

from app.paths import control_dir
from app.stores import account as store

DEFAULT_PRODUCT = "Lakehouse Studio"
MAX_UPLOAD_BYTES = 1024 * 1024
MAX_PIXELS = 24_000_000  # refuse decompression bombs before decoding
MAX_EDGE = 512
LOGO_URL = "/api/auth/branding/logo"


class LogoError(ValueError):
    """A problem with the uploaded logo whose message is safe to show."""


def _path():
    return control_dir() / "branding" / "logo.png"


def save_logo(data: bytes) -> dict[str, Any]:
    if not data:
        raise LogoError("Choose an image file")
    if len(data) > MAX_UPLOAD_BYTES:
        raise LogoError("The logo must be at most 1 MiB")
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.format not in ("PNG", "JPEG", "WEBP"):
                raise LogoError("The logo must be a PNG, JPEG or WebP image")
            if probe.width * probe.height > MAX_PIXELS:  # Pillow only warns between the limit and twice the limit, so the cap is enforced here, before any pixel is decoded
                raise LogoError("The logo image has too many pixels; use one of at most 24 megapixels")
            probe.load()
            image = probe.convert("RGBA")
    except LogoError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise LogoError("That file is not a readable PNG, JPEG or WebP image") from None
    image.thumbnail((MAX_EDGE, MAX_EDGE))
    out = io.BytesIO()
    image.save(out, format="PNG", optimize=True)
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(out.getvalue())
    tmp.replace(path)
    return logo_view()


def remove_logo() -> None:
    _path().unlink(missing_ok=True)


def logo_bytes() -> bytes | None:
    try:
        return _path().read_bytes()
    except OSError:
        return None


def _version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:10]


def logo_view() -> dict[str, Any]:
    data = logo_bytes()
    return {"set": data is not None, "url": f"{LOGO_URL}?v={_version(data)}" if data else None, "bytes": len(data) if data else 0}


def public_view() -> dict[str, Any]:
    """The branding the login page, invitation page and reset pages show. Contains nothing secret."""
    s = store.get_settings()
    return {"product_name": s["brand_product_name"] or DEFAULT_PRODUCT, "org_name": s["account_name"] if s["account_name"] != store.DEFAULT_ACCOUNT_NAME else "",
            "accent": s["brand_accent"] or None, "welcome": s["brand_welcome"], "terms_url": s["brand_terms_url"], "privacy_url": s["brand_privacy_url"],
            "support_contact": s["brand_support_contact"], "logo_url": logo_view()["url"]}


def product_name() -> str:
    return store.get_settings()["brand_product_name"] or DEFAULT_PRODUCT
