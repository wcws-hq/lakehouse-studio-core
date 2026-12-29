# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Subprocess entry point: `python -m app.vector.parse_worker <input file> <output markdown file>`.

Documents are converted with docling in their own process because docling pulls in torch and large models; a crash or a memory spike here
must not take the API down.
"""
import sys
from pathlib import Path

from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, PdfFormatOption


def main(src: str, dst: str) -> None:
    pdf = PdfPipelineOptions(do_ocr=False, do_table_structure=True)
    converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pdf)})
    result = converter.convert(src)
    Path(dst).write_text(result.document.export_to_markdown(), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
