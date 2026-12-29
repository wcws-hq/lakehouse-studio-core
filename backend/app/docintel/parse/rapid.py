# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""RapidOCR (PP-OCR models on ONNX Runtime): how the engine is built, and the page-orientation check that runs before a scanned image is read.

A scan that was fed sideways or upside down is recognised line by line (the line classifier turns each line the right way up), but layout analysis then sees a rotated page and
the lines come out in the wrong order and joined wrongly. `upright_copy` finds out which way up the page is from the text lines themselves (are they horizontal, and does the
line classifier call them upside down) and writes a turned copy, so Docling gets an upright page. A page that is already upright, has too few lines to judge, or whose lines
disagree is left alone. Used by the conversion worker process, so it imports nothing of Document Intelligence but `offline`.
"""
from pathlib import Path
from typing import Any

from app.docintel.parse.offline import forbid_downloads

MAX_SIDE = 1280  # the check runs on a reduced copy: orientation does not need the pixels
MIN_LINES = 3  # fewer detected lines than this and the page is not judged
CONFIDENT = 0.8  # a line classification below this is not counted
AGREE = 0.8  # share of the counted lines that must agree before the page is turned
TALL = 1.2  # a detected line box this much taller than wide is a sideways line
_engine: Any = None


def build(code: str) -> Any:
    """A RapidOCR engine (small PP-OCRv6 detector and recogniser for the language model `code`, mobile line classifier). Raises `ModelNotInstalled` when a model is missing."""
    from rapidocr import ModelType, OCRVersion, RapidOCR

    forbid_downloads()
    return RapidOCR(params={"Global.log_level": "warning", "Det.ocr_version": OCRVersion.PPOCRV6, "Det.lang_type": "ch", "Det.model_type": ModelType.SMALL,
                            "Cls.ocr_version": OCRVersion.PPOCRV4, "Cls.lang_type": "ch", "Cls.model_type": ModelType.MOBILE,
                            "Rec.ocr_version": OCRVersion.PPOCRV6, "Rec.lang_type": code, "Rec.model_type": ModelType.SMALL})


def turn_needed(image: Any) -> int:
    """Degrees, counter-clockwise, that turn `image` so its text reads upright: 0, 90, 180 or 270. 0 when the text cannot be judged."""
    import numpy as np
    from rapidocr.main import RapidOCRError

    global _engine
    if _engine is None:
        _engine = build("ch")
    small = image.convert("RGB")
    small.thumbnail((MAX_SIDE, MAX_SIDE))
    try:
        crops, det = _engine.detect_and_crop(np.asarray(small), {"preprocess": {"ratio_h": 1.0, "ratio_w": 1.0}})
    except RapidOCRError:  # no text on the page
        return 0
    if det.boxes is None or len(det.boxes) < MIN_LINES:
        return 0
    _, cls = _engine.cls_and_rotate(crops)
    counted = [label for label, score in cls.cls_res if float(score) >= CONFIDENT]
    if len(counted) < MIN_LINES:
        return 0
    upside_down = sum(label == "180" for label in counted) / len(counted)
    sideways = sum((max(p[1] for p in b) - min(p[1] for p in b)) > TALL * (max(p[0] for p in b) - min(p[0] for p in b)) for b in det.boxes) / len(det.boxes)
    flipped = upside_down >= AGREE
    straight = upside_down <= 1 - AGREE
    if sideways > 0.5:  # the lines are cut out turned a quarter; upside down then means the page needs the quarter turn the other way
        return 270 if flipped else 90 if straight else 0
    return 180 if flipped else 0


def upright_copy(path: Path, folder: Path) -> tuple[Path, list[str]]:
    """(the image to read, warnings): `path` itself when every page is upright, else a copy in `folder` with the sideways or upside-down pages turned."""
    from PIL import Image

    turns: list[int] = []
    with Image.open(path) as im:
        frames = int(getattr(im, "n_frames", 1) or 1)
        for n in range(frames):
            im.seek(n)
            turns.append(turn_needed(im))
        if not any(turns):
            return path, []
        pages = []
        for n, turn in enumerate(turns):
            im.seek(n)
            frame = im.convert("RGB")
            pages.append(frame.rotate(turn, expand=True, fillcolor="white") if turn else frame)
    if len(pages) == 1:
        out = folder / "upright.png"
        pages[0].save(out, format="PNG")
    else:
        out = folder / "upright.tiff"
        pages[0].save(out, format="TIFF", save_all=True, append_images=pages[1:], compression="tiff_lzw")
    warnings = [f"{'The page' if frames == 1 else f'Page {n + 1}'} was {'upside down' if turn == 180 else 'sideways'}; it was turned {turn} degrees counter-clockwise before it was read"
                for n, turn in enumerate(turns) if turn]
    return out, warnings
