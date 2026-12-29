# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The setup companion's in-process Delta Sharing provider. Only its synthetic table is shared."""
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
import pyarrow.parquet as pq
from delta_sharing.protocol import Metadata, Table
from deltalake import DeltaTable, write_deltalake
from fastapi import HTTPException

from app import marketplace_stage
from app.sharing import protocol

TABLE = Table(share="example", schema="retail", name="products")


@dataclass(frozen=True)
class Snapshot:
    metadata: Metadata
    rows: pa.Table
    files: int
    size: int

    def stage(self, dest: Path, row_limit: int | None) -> int:
        rows = self.rows.slice(0, row_limit)
        marketplace_stage.check_declared(f"{TABLE.share}.{TABLE.schema}.{TABLE.name}", self.files, self.size, rows.num_rows,
                                         marketplace_stage.Limits.current(), row_limit)
        pq.write_table(rows, dest)
        return rows.num_rows


@cache
def snapshot() -> Snapshot:
    """Build the fixed snapshot once per process, using the provider's metadata and file listing without HTTP or a recipient token."""
    with TemporaryDirectory(prefix="sharing-example-") as folder:
        products = pa.table({"sku": [101, 102, 103, 104], "product": ["Notebook", "Pencil", "Ruler", "Eraser"], "price_cents": [450, 80, 200, 125]})
        write_deltalake(folder, products, description="Sample stationery prices in cents.")
        delta = DeltaTable(folder)
        protocol.check_readable(delta)
        metadata = Metadata.from_json(protocol.metadata_line(delta, {"name": TABLE.name})["metaData"])
        root = Path(folder)
        files = protocol.snapshot_files(delta, root)
        rows = pa.concat_tables([pq.read_table(root / f.path) for f in files])
        return Snapshot(metadata, rows, len(files), sum(f.size for f in files))


def read(table: Table) -> Snapshot:
    if table != TABLE:
        raise HTTPException(404, "This table is not shared by the local example provider.")
    return snapshot()
