# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Data ingestion: dlt-based pipelines that land files, databases, REST APIs and object storage in an engine.

Importing this package stays cheap. dlt itself is imported lazily by the modules that need it.
"""
import os

# dlt phones home by default and looks for config in the working directory; this app passes every setting explicitly.
os.environ.setdefault("RUNTIME__DLTHUB_TELEMETRY", "false")
# Files read from one folder can infer different types for the same column (an all-integer file next to a file with decimals).
# "default" keeps compatible batches together and stages the rest separately; the sink unions them by name and widens the type.
os.environ.setdefault("DATA_WRITER__ARROW_CONCAT_PROMOTE_OPTIONS", "default")
