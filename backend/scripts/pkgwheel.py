# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A wheel built with the standard library, for the checks that install packages (check_packages.py, check_notebooks.py, check_jobs.py, check_apps.py): one module,
METADATA, WHEEL and an empty RECORD. pip installs it from a local folder in offline mode, so nothing is downloaded."""
import io
import zipfile


def make_wheel(name: str = "tinypkg", version: str = "1.0", requires: tuple[str, ...] = (), body: str | None = None) -> tuple[str, bytes]:
    """(file name, bytes) of a pure-Python wheel whose module `name` holds `VALUE` (the major version followed by 42) unless `body` says otherwise."""
    filename = f"{name}-{version}-py3-none-any.whl"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"{name}/__init__.py", body if body is not None else f"VALUE = {version.split('.')[0]}42\n")
        dist = f"{name}-{version}.dist-info"
        meta = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n" + "".join(f"Requires-Dist: {r}\n" for r in requires)
        z.writestr(f"{dist}/METADATA", meta)
        z.writestr(f"{dist}/WHEEL", "Wheel-Version: 1.0\nGenerator: check\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        z.writestr(f"{dist}/RECORD", "")
    return filename, buf.getvalue()
