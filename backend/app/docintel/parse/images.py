# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Page images of a parse: `p<N>.png` (full) and `t<N>.jpg` (thumbnail) in the parse's artifact folder.

Kept free of other Document Intelligence imports so the conversion worker process can use it without loading the server's configuration and stores.
"""
from pathlib import Path
from typing import Any

MAX_SIDE = 1600  # longest side of a stored page image, in pixels
THUMB_WIDTH = 240
RENDER_SCALE = 1.5  # times 72 dpi, before the size cap


def render_scale(width: float, height: float) -> float:
    """The scale at which a page of `width` x `height` points is drawn for storage: 1.5x, but never above `MAX_SIDE` pixels on the long side."""
    return min(RENDER_SCALE, MAX_SIDE / max(width, height, 1.0))


def save_page_image(image: Any, number: int, out_dir: Path) -> dict[str, Any]:
    """Writes the full image and the thumbnail of page `number` from a PIL image and returns the `PageImage` fields (paths relative to `out_dir`)."""
    from PIL import Image

    img = image.convert("RGB")
    if max(img.size) > MAX_SIDE:
        k = MAX_SIDE / max(img.size)
        img = img.resize((max(1, round(img.width * k)), max(1, round(img.height * k))), Image.LANCZOS)
    out_dir.mkdir(parents=True, exist_ok=True)
    img.save(out_dir / f"p{number}.png", format="PNG", compress_level=6)
    thumb = img.resize((THUMB_WIDTH, max(1, round(img.height * THUMB_WIDTH / img.width))), Image.LANCZOS) if img.width > THUMB_WIDTH else img
    thumb.save(out_dir / f"t{number}.jpg", format="JPEG", quality=80)
    return {"thumb": f"t{number}.jpg", "full": f"p{number}.png", "width_px": img.width, "height_px": img.height}
