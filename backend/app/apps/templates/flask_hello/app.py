# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from flask import Flask, jsonify

app = Flask(__name__)

PAGE = """<!doctype html>
<meta charset="utf-8">
<title>Hello world</title>
<body style="font-family: system-ui, sans-serif; margin: 48px;">
  <h1>Hello world</h1>
  <p>This Flask app is running inside Lakehouse Studio. Edit app.py in the Source tab, then restart the app.</p>
  <p><a href="api/hello">api/hello</a> returns JSON.</p>
</body>
"""


@app.get("/")
def index():
    return PAGE


@app.get("/api/hello")
def hello():
    return jsonify(message="Hello from Flask")
