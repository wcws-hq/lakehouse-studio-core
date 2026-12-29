# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The built-in parsers and OCR engines."""
from typing import Any


def register(registry: Any) -> None:
    from app.docintel.parse.docling_parser import DoclingParser
    from app.docintel.parse.native import DocxParser, EmlParser, HtmlParser, PptxParser, TextParser, XlsxParser
    from app.docintel.parse.ocr import OcrPagesParser, RapidOcrEngine, TesseractCliEngine
    from app.docintel.parse.pdftext import PdfTextParser

    for parser in (TextParser(), HtmlParser(), DocxParser(), PptxParser(), XlsxParser(), EmlParser(), PdfTextParser(), DoclingParser(), OcrPagesParser()):
        registry.register("parser", parser)
    for engine in (RapidOcrEngine(), TesseractCliEngine()):
        registry.register("ocr", engine)
