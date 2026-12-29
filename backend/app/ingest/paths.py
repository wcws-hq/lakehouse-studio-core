# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from pathlib import Path

from app.paths import data_dir

DATASET = "ds"  # the dlt dataset name staged files are written under: <stage>/ds/<table>/*.parquet
DATA = data_dir("ingest")
UPLOADS = DATA / "uploads"  # files received but not yet attached to a pipeline: UPLOADS/<token>/<filename>
PIPELINES = DATA / "pipelines"  # PIPELINES/<id>/{files,dlt,stage,backup,work}


def pipeline_dir(pipeline_id: int) -> Path:
    return PIPELINES / str(pipeline_id)
