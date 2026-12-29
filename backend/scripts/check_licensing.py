#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Check About metadata, bundled documents and dependency licenses from the source tree."""
import platform
import re
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from app import licensing  # noqa: E402

if sys.argv[1:]:
    sys.exit("usage: check_licensing.py")

failures: list[str] = []


def expect(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + detail}")
    if not ok:
        failures.append(name)


meta = dict(line.split("=", 1) for line in (REPO / ".copyright").read_text().splitlines() if "=" in line and not line.startswith("#"))
info = licensing.about()
expect("About identifies the build", bool(info["version"]) and info["copyright"] == f"Copyright (c) {meta['year']} {meta['owner']}")
expect("About identifies the core license", info["license_id"] == meta["license_id"] == "Apache-2.0" and info["license_name"] == meta["license_name"])
expect("About lists the shipped documents", {doc["id"] for doc in info["documents"] if doc["available"]} == {"license", "notice", "third-party"})
inventory = "THIRD_PARTY_LICENSES.linux-x86_64.md" if sys.platform == "linux" and platform.machine() == "x86_64" else "THIRD_PARTY_LICENSES.md"
for doc_id, filename in (("license", "LICENSE"), ("notice", "NOTICE"), ("third-party", inventory)):
    doc = licensing.document(doc_id)
    expect(f"About serves {filename}", bool(doc and doc["text"] and doc["text"] == (REPO / filename).read_text("utf-8")))
expect("unknown document id is refused", licensing.document("../LICENSE") is None and licensing.document("nope") is None)
gate = subprocess.run([sys.executable, str(Path(__file__).with_name("third_party_gate.py"))], capture_output=True, text=True)
print(gate.stdout, end="")
expect("the third-party license gate passes", gate.returncode == 0, gate.stderr.strip() or "see the lines above")

brand = (REPO / "frontend" / "src" / "lib" / "brand.ts").read_text()
owner = re.search(r'COPYRIGHT_OWNER = "([^"]*)"', brand)
year = re.search(r'COPYRIGHT_YEAR = "([^"]*)"', brand)
expect("brand.ts copyright matches .copyright", bool(owner and year) and owner.group(1) == meta["owner"] and year.group(1) == meta["year"],
       "update COPYRIGHT_OWNER / COPYRIGHT_YEAR in frontend/src/lib/brand.ts")

print("FAILED: " + ", ".join(failures) if failures else "all licensing checks passed")
sys.exit(1 if failures else 0)
