# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

app = FastAPI(title="Hello world")

PAGE = """<!doctype html>
<meta charset="utf-8">
<title>Hello world</title>
<body style="font-family: system-ui, sans-serif; margin: 48px;">
  <h1>Hello world</h1>
  <p>This FastAPI app is running inside Lakehouse Studio. Edit app.py in the Source tab, then restart the app.</p>
  <p><a href="api/hello">api/hello</a> returns JSON and <a href="docs">docs</a> shows the interactive API reference.</p>
</body>
"""


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return PAGE


@app.get("/api/hello")
def hello() -> dict:
    return {"message": "Hello from FastAPI"}
