#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""The open-source license gate of the production environment: nothing proprietary, unlicensed or strongly copyleft may be installed.

    .venv/bin/python scripts/third_party_gate.py

Checks that no proprietary or unknown-license package is installed (except the reviewed ALLOWED entries below), that litellm-enterprise is excluded by the uv
override, and that no NVIDIA CUDA wheel is in the production lock. check_licensing.py runs this gate.
Exits non-zero when a check fails.
"""
import importlib.metadata as md
import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent

failures: list[str] = []


def expect(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + detail}")
    if not ok:
        failures.append(name)


# Reviewed exceptions: package name (normalised) -> why it is acceptable. Anything proprietary, unknown or strong copyleft that is not listed fails.
ALLOWED: dict[str, str] = {
    "qrcode": "Metadata also carries a stray 'Other/Proprietary License' classifier, but the shipped LICENSE file is the plain 3-clause BSD text (Lincoln Loop). Reviewed 2026-10-18.",
}
FORBIDDEN_PREFIXES = ("nvidia-", "cuda-", "triton")  # NVIDIA CUDA wheels must not be in the production lock (torch comes from the CPU index on Linux)


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


spec = importlib.util.spec_from_file_location("gen_third_party", REPO / "scripts" / "gen_third_party.py")
gtp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gtp)

uv = shutil.which("uv")
export = subprocess.run([uv, "export", "--no-dev", "--frozen", "--no-hashes", "--no-emit-project"], cwd=BACKEND, capture_output=True, text=True) if uv else None
expect("uv export of the production lock works", export is not None and export.returncode == 0, "uv is missing or the lock is stale" if export is None else export.stderr)
if export is not None and export.returncode == 0:
    lines = [ln for ln in export.stdout.splitlines() if re.match(r"^[A-Za-z0-9_.\-]+(\[[^\]]*\])?==", ln)]
    live = {norm(re.match(r"^([A-Za-z0-9_.\-]+)", ln).group(1)) for ln in lines if "sys_platform == 'never'" not in ln}
    expect("litellm-enterprise (proprietary) is not in the production lock", "litellm-enterprise" not in live,
           "restore override-dependencies = [\"litellm-enterprise ; sys_platform == 'never'\"] in backend/pyproject.toml, then uv lock")
    gpu = sorted(n for n in live if n.startswith(FORBIDDEN_PREFIXES))
    expect("no NVIDIA CUDA wheels in the production lock", not gpu, ", ".join(gpu) + ": torch and torchvision must come from the pytorch-cpu index on Linux")
    full = subprocess.run([uv, "export", "--frozen", "--no-hashes", "--no-emit-project"], cwd=BACKEND, capture_output=True, text=True).stdout
    dev_only = {norm(m.group(1)) for m in re.finditer(r"^([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?==", full, re.M)} - live - {"litellm-enterprise"}
else:
    live, dev_only = set(), set()

expect("litellm-enterprise is not installed", not any(norm(d.metadata["Name"] or "") == "litellm-enterprise" for d in md.distributions()),
       "run uv sync --frozen in backend/ (the override removes it)")
expect("litellm_enterprise is not importable", importlib.util.find_spec("litellm_enterprise") is None, "uv sync --frozen")

bad: list[str] = []
checked = 0
for dist in md.distributions():
    name = dist.metadata["Name"] or ""
    if norm(name) in dev_only:
        continue  # installed for development only (dependency group "dev"), not shipped
    meta = dist.metadata
    classifiers = [c.split("::", 1)[1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::") and c != "License :: OSI Approved"]
    info = gtp.classify(meta.get("License-Expression"), meta.get("License"), classifiers, gtp.hint_from_files(gtp.dist_files(dist, gtp.LICENSE_FILE)))
    checked += 1
    flagged = info["severity"] in (gtp.PROPRIETARY, gtp.UNKNOWN, gtp.STRONG) or "proprietary" in (info["review"] or "").lower()
    if flagged and norm(name) not in ALLOWED:
        bad.append(f"{name} {dist.version} ({info['label']}; {info['review'] or 'declared license'})")
expect(f"no proprietary, unknown or strong-copyleft license among {checked} installed packages", not bad,
       "; ".join(bad) + ". Remove the package, or add a reviewed entry with a reason to ALLOWED in this script")

print("FAILED: " + ", ".join(failures) if failures else "all third-party license checks passed")
sys.exit(1 if failures else 0)
