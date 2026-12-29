# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""App templates. Each template is a directory under templates/ copied into a new app's source directory,
together with the shared lakehouse.py helper.

`category` groups templates on the create page. `resources` lists what the template needs before it can run, using
the resource types of app.apps.resources.
"""
import shutil
from pathlib import Path
from typing import Any

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
SHARED_DIR = TEMPLATES_DIR / "_shared"

# Directory used for a custom app that has no template; one per framework.
BLANK = {"streamlit": "streamlit_hello", "fastapi": "fastapi_hello", "flask": "flask_hello"}

WAREHOUSE = {"key": "sql-warehouse", "type": "sql_warehouse", "description": "The SQL warehouse the app uses to query data."}

TEMPLATES: list[dict[str, Any]] = [
    {"id": "streamlit_hello", "name": "Hello world", "kind": "streamlit", "category": "hello", "resources": [],
     "description": "Create a simple app."},
    {"id": "flask_hello", "name": "Hello world", "kind": "flask", "category": "hello", "resources": [],
     "description": "Create a simple app."},
    {"id": "fastapi_hello", "name": "Hello world", "kind": "fastapi", "category": "hello", "resources": [],
     "description": "Create a simple app."},
    {"id": "streamlit_explorer", "name": "Warehouse explorer", "kind": "streamlit", "category": "dashboard", "resources": [WAREHOUSE],
     "description": "Pick a table, browse its rows, inspect columns and draw a simple chart."},
    {"id": "streamlit_sql", "name": "SQL runner", "kind": "streamlit", "category": "dashboard", "resources": [WAREHOUSE],
     "description": "Write SQL against the warehouse, see the result grid and download it as CSV."},
    {"id": "streamlit_starter", "name": "Warehouse starter", "kind": "streamlit", "category": "dashboard", "resources": [WAREHOUSE],
     "description": "A minimal Streamlit app with the warehouse helper imported and one query."},
    {"id": "fastapi_json_api", "name": "JSON API over the warehouse", "kind": "fastapi", "category": "dashboard", "resources": [WAREHOUSE],
     "description": "A FastAPI service with /tables, /rows and /query endpoints and a small HTML page."},
]


def listing() -> list[dict[str, Any]]:
    out = []
    for t in TEMPLATES:
        files = sorted(p.name for p in (TEMPLATES_DIR / t["id"]).iterdir() if p.is_file()) + ["lakehouse.py"]
        out.append({**t, "files": sorted(files)})
    return out


def get(template_id: str) -> dict[str, Any] | None:
    return next((t for t in TEMPLATES if t["id"] == template_id), None)


def materialize(template_id: str, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=False)
    try:
        for src in (TEMPLATES_DIR / template_id).iterdir():
            if src.is_file():
                shutil.copy2(src, target / src.name)
        shutil.copy2(SHARED_DIR / "lakehouse.py", target / "lakehouse.py")
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise


_OLD_HEADERS = '"x-lakehouse-app-id": APP_ID})'
_NEW_HEADERS = '"x-lakehouse-app-id": APP_ID, "x-lakehouse-app-token": os.environ.get("LAKEHOUSE_APP_TOKEN", "")})'


def upgrade_helper(directory: Path) -> None:
    """Apps created before app credentials existed carry a lakehouse.py that sends only the app id; make it send the token too.
    Copies the user has changed beyond that line are left as they are apart from this one edit."""
    path = directory / "lakehouse.py"
    if path.is_symlink():  # a sandboxed app can plant a link here; the platform never writes through one
        return
    try:
        text = path.read_text()
    except OSError:
        return
    if "x-lakehouse-app-token" not in text and _OLD_HEADERS in text:
        path.write_text(text.replace(_OLD_HEADERS, _NEW_HEADERS))
