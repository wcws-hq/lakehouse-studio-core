#!/usr/bin/env python3
# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Regenerate THIRD_PARTY_LICENSES.md and NOTICE from the dependency metadata that is actually installed.

    python scripts/gen_third_party.py            # writes THIRD_PARTY_LICENSES.md and NOTICE at the repository root
    python scripts/gen_third_party.py --check    # exit 1 when either file is out of date (nothing is written)
    python scripts/gen_third_party.py --texts-out dist/third-party-license-texts.md   # also write every license text found (for a distribution)

Sources (nothing is typed in by hand except the VENDORED list below, unknown stays UNKNOWN):
  Python  the production lock (`uv export --no-dev --frozen` in backend/) read against the installed environment (backend/.venv):
          License-Expression, License and Trove classifiers of each distribution, then the license file shipped inside it.
  Node    `pnpm licenses list --prod --json` in frontend/ (development-only packages are not shipped and are left out).
  Vendored  source files copied into this repository are in no package metadata, so they are declared by hand in VENDORED (name, source, license
          text, files). They get their own section in THIRD_PARTY_LICENSES.md and a full entry in NOTICE; add a new vendored file there.
Packages in the lock that this platform does not install (CUDA wheels on Linux, pywin32 on Windows) are listed apart, without a license,
because their metadata is not available here. Run it on the platform you ship, or review that section by hand.

Run `make licenses` (needs uv, pnpm and an installed backend and frontend: `make install`).
"""
import argparse
import importlib.metadata as md
import json
import platform
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND, FRONTEND = ROOT / "backend", ROOT / "frontend"

PERMISSIVE, WEAK, STRONG, PROPRIETARY, UNKNOWN = 0, 1, 2, 3, 4

# Source files copied into the repository by hand (no package manager knows about them). Each keeps its upstream copyright notice in a header comment.
NATURAL_EARTH_TERMS = """All versions of Natural Earth raster + vector map data found on the Natural Earth website are in the public domain. You may use the maps in any manner,
including modifying the content and design, electronic dissemination, and offset printing. The primary authors, Tom Patterson and Nathaniel Vaughn Kelso,
and all other contributors renounce all financial claim to the maps and invites you to use them for personal, educational, and commercial purposes.

No permission is needed to use Natural Earth. Crediting the authors is unnecessary.

(Terms of use, https://www.naturalearthdata.com/about/terms-of-use/, read 2026-10-17.)"""
VENDORED = [
    {"name": "Natural Earth map data", "version": "110m admin 0 countries and admin 1 states and provinces", "label": "Public domain", "copyright": "Tom Patterson, Nathaniel Vaughn Kelso and the Natural Earth contributors (no copyright claimed)", "kind": "GeoJSON", "what": "data",
     "source": "https://www.naturalearthdata.com/ (terms: https://www.naturalearthdata.com/about/terms-of-use/); vector files from https://github.com/nvkelso/natural-earth-vector",
     "files": ["frontend/src/components/charts/geo/world.json", "frontend/src/components/charts/geo/us-states.json"],
     "use": "the built-in geometry of the map charts (world countries, US states), simplified by frontend/scripts/build_geo.py; no map tile service or other outside fetch is used",
     "terms": "Public domain: no permission is needed and crediting the authors is unnecessary. To cite the data, the authors suggest the line \"Made with Natural Earth.\"",
     "text": NATURAL_EARTH_TERMS},
]
# Manual-review flags that were read and resolved: package -> what was found. A resolved package still shows in the table, marked reviewed.
REVIEWED = {
    "qrcode": "reviewed: the shipped LICENSE file is the plain 3-clause BSD text; the 'Other/Proprietary' classifier is a stray tag",
    "text-unidecode": "reviewed: dual licensed Artistic License or GPL-2.0-or-later; we use it under the Artistic License (unmodified), so the GPL does not apply to us",
}
CATEGORY_NAMES = {PERMISSIVE: "Permissive", WEAK: "Weak copyleft or conditions", STRONG: "Strong copyleft", PROPRIETARY: "Proprietary", UNKNOWN: "UNKNOWN (manual review)"}

# (regex on lower-cased text, severity, canonical label or None to keep the declared text). First match of the highest severity wins.
FAMILIES: list[tuple[str, int, str | None]] = [
    (r"\bagpl|affero", STRONG, "AGPL"),
    (r"\blgpl|lesser general public|library general public|gnu library", WEAK, "LGPL"),
    (r"\bgpl|general public license", STRONG, "GPL"),
    (r"\bsspl|server side public", STRONG, "SSPL"),
    (r"cc-by-sa|cc by-sa|creative commons.*share", STRONG, "CC-BY-SA"),
    (r"\bmpl|mozilla public", WEAK, "MPL-2.0"),
    (r"\bepl|eclipse public", WEAK, "EPL"),
    (r"\bcddl", WEAK, "CDDL"),
    (r"artistic", WEAK, "Artistic"),
    (r"proprietary", PROPRIETARY, "Proprietary"),
    (r"\bapache|\basl\b", PERMISSIVE, "Apache-2.0"),
    (r"\bmit-0\b", PERMISSIVE, "MIT-0"),
    (r"\bmit-cmu\b", PERMISSIVE, "MIT-CMU"),
    (r"\bmit\b", PERMISSIVE, "MIT"),
    (r"\b0bsd\b", PERMISSIVE, "0BSD"),
    (r"bsd[- ]?3|3[- ]clause bsd|new bsd|modified bsd", PERMISSIVE, "BSD-3-Clause"),
    (r"bsd[- ]?2|2[- ]clause bsd|simplified bsd|freebsd", PERMISSIVE, "BSD-2-Clause"),
    (r"\bbsd\b", PERMISSIVE, "BSD"),
    (r"\bisc\b", PERMISSIVE, "ISC"),
    (r"\bpsf|python software foundation|\bpsfl\b|cnri-python", PERMISSIVE, "PSF-2.0"),
    (r"unlicense", PERMISSIVE, "Unlicense"),
    (r"\bcc0\b|public domain", PERMISSIVE, "CC0-1.0"),
    (r"\bzlib\b", PERMISSIVE, "Zlib"),
    (r"\bzpl\b", PERMISSIVE, "ZPL-2.1"),
    (r"\bafl\b", PERMISSIVE, "AFL-2.1"),
    (r"\bbsl-1\.0\b", PERMISSIVE, "BSL-1.0"),
    (r"\bhpnd\b", PERMISSIVE, "HPND"),
    (r"\bblueoak|\bcc-by-4|\bpython-2\.0", PERMISSIVE, None),
]
# Distinct, well-known names that regexes would merge or mislabel.
GENERIC = {"BSD": {"BSD-3-Clause", "BSD-2-Clause"}, "MIT": {"MIT-0", "MIT-CMU"}}
ALIASES = {"apache license 2.0": "Apache-2.0", "apache software license": "Apache-2.0", "apache 2.0": "Apache-2.0", "apache-2": "Apache-2.0", "apache 2": "Apache-2.0", "apache v2": "Apache-2.0", "apache": "Apache-2.0"}


def families(text: str) -> list[tuple[int, str]]:
    """Every license family named in free text, as (severity, label)."""
    low = text.lower()
    found: dict[str, int] = {}
    for pattern, severity, label in FAMILIES:
        if re.search(pattern, low):
            # LGPL text also contains "general public license"; the GPL rule must not fire when the only hit is inside an LGPL name.
            if label == "GPL" and re.search(r"\blgpl|lesser general|library general|gnu library", low) and not re.search(r"(?<!l)\bgpl|(?<!lesser )(?<!library )general public license", low.replace("lesser general public license", "").replace("library general public license", "")):
                continue
            found[label or text.strip()] = severity
    for generic, specific in GENERIC.items():  # "BSD-3-Clause" also matches the bare "BSD" rule; keep the specific label only
        if generic in found and specific & found.keys():
            del found[generic]
    return [(sev, lab) for lab, sev in found.items()]


class Expr:
    """Tiny SPDX-style evaluator: OR = the user may choose (least restrictive), AND = all apply (most restrictive)."""

    def __init__(self, text: str) -> None:
        self.tokens = re.findall(r"\(|\)|\bAND\b|\bOR\b|\bWITH\b\s+[\w.\-]+|[^()]+?(?=\s+(?:AND|OR|WITH)\b|\(|\)|$)", text.strip())
        self.i = 0

    def parse(self) -> tuple[int, str]:
        sev, label = self._and_group_or()
        return sev, label

    def _peek(self) -> str | None:
        return self.tokens[self.i].strip() if self.i < len(self.tokens) else None

    def _and_group_or(self) -> tuple[int, str]:
        parts = [self._and()]
        while self._peek() == "OR":
            self.i += 1
            parts.append(self._and())
        best = min(parts, key=lambda p: p[0])
        return best[0], (best[1] if len(parts) == 1 else " OR ".join(p[1] for p in parts))

    def _and(self) -> tuple[int, str]:
        parts = [self._atom()]
        while self._peek() == "AND":
            self.i += 1
            parts.append(self._atom())
        return max(p[0] for p in parts), " AND ".join(dict.fromkeys(p[1] for p in parts))

    def _atom(self) -> tuple[int, str]:
        token = self._peek()
        if token == "(":
            self.i += 1
            result = self._and_group_or()
            if self._peek() == ")":
                self.i += 1
            return result
        self.i += 1
        if token is None:
            return UNKNOWN, "UNKNOWN"
        label = token
        while (self._peek() or "").startswith("WITH"):
            label += " " + self.tokens[self.i].strip()
            self.i += 1
        return classify_atom(label)


def classify_atom(text: str) -> tuple[int, str]:
    if text.strip().lower() in ALIASES:
        return PERMISSIVE, ALIASES[text.strip().lower()]
    fam = families(text)
    if not fam:
        return UNKNOWN, text.strip() or "UNKNOWN"
    sev = max(s for s, _ in fam)
    top = [label for s, label in fam if s == sev]
    # A single SPDX-like id keeps its exact spelling when it is more specific than the family label (LGPL-3.0-only, GPL-2.0-or-later, BSD-3-Clause).
    if re.fullmatch(r"[A-Za-z0-9.+\-]+(?: WITH [\w.\-]+)?", text.strip()) and re.search(r"\d", text) and len(fam) == 1:
        return sev, text.strip()
    return sev, ALIASES.get(text.strip().lower(), top[0] if len(top) == 1 else " AND ".join(top))


def classify(expression: str | None, free: str | None, classifiers: list[str], file_hint: str | None) -> dict:
    """Pick the most reliable declaration: SPDX expression, then a short License field, then classifiers, then the shipped license file."""
    source, text = None, None
    free_line = (free or "").strip().splitlines()[0].strip() if (free or "").strip() else ""
    if expression and expression.strip():
        source, text = "expression", expression.strip()
    elif free_line and len(free_line) <= 80 and families(free_line):
        source, text = "License field", free_line
    elif classifiers and any(families(c) for c in classifiers):
        source, text = "classifiers", " OR ".join(dict.fromkeys(c for c in classifiers if families(c)))
        if len([c for c in classifiers if families(c)]) > 1 and "OR" in text:
            text = " AND ".join(dict.fromkeys(c for c in classifiers if families(c)))  # several classifiers without an expression: assume all apply
    elif file_hint:
        source, text = "license file", file_hint
    if text is None:
        return {"severity": UNKNOWN, "label": "UNKNOWN", "source": "none", "review": "no license metadata or recognisable license file"}
    sev, label = Expr(text).parse() if source == "expression" or " OR " in text or " AND " in text else classify_atom(text)
    review = None
    if sev == UNKNOWN:
        review = f"declared as {text!r}, not recognised"
    # A classifier that names something stricter than the chosen declaration is a disagreement a person should look at.
    stricter = [c for c in classifiers if families(c) and max(s for s, _ in families(c)) > sev]
    if stricter and source != "classifiers":
        review = f"classifiers also list {', '.join(stricter)}"
    if source == "classifiers" and sev == PERMISSIVE and any("Proprietary" in c for c in classifiers):
        review = "classifiers also list a proprietary license"
    return {"severity": sev, "label": label if source != "license file" else f"{label} (from license file)", "source": source, "review": review}


LICENSE_FILE = re.compile(r"(^|/)(LICEN[CS]E|COPYING|COPYRIGHT)[^/]*$", re.I)
NOTICE_FILE = re.compile(r"(^|/)NOTICE[^/]*$", re.I)
TEXT_HINTS = [
    (r"apache license\s+version 2\.0", "Apache-2.0"), (r"permission is hereby granted, free of charge", "MIT"),
    (r"redistribution and use in source and binary forms", "BSD (see text)"), (r"permission to use, copy, modify, and/or distribute", "ISC"),
    (r"mozilla public license", "MPL-2.0"), (r"gnu lesser general public license", "LGPL"), (r"gnu general public license", "GPL"),
]


def dist_files(dist: md.Distribution, pattern: re.Pattern) -> list[tuple[str, str]]:
    out = []
    for f in dist.files or []:
        if pattern.search(str(f)):
            try:
                out.append((str(f), Path(f.locate()).read_text("utf-8", errors="replace")))
            except OSError:
                pass
    return out


def hint_from_files(files: list[tuple[str, str]]) -> str | None:
    for _, text in files:
        head = text[:3000].lower()
        for pattern, label in TEXT_HINTS:
            if re.search(pattern, head):
                return label
    return None


def python_packages() -> tuple[list[dict], list[dict]]:
    uv = shutil.which("uv")
    if not uv:
        sys.exit("uv is required (https://docs.astral.sh/uv/)")
    exported = subprocess.run([uv, "export", "--no-dev", "--frozen", "--no-hashes", "--no-emit-project"], cwd=BACKEND, capture_output=True, text=True, check=True).stdout
    locked = {}
    for line in exported.splitlines():
        m = re.match(r"^([A-Za-z0-9_.\-]+)(?:\[[^\]]*\])?==([^\s;]+)", line)
        if m:
            locked[m.group(1)] = m.group(2)
    installed, missing = [], []
    for name, version in sorted(locked.items(), key=lambda kv: kv[0].lower()):
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            missing.append({"name": name, "version": version})
            continue
        meta = dist.metadata
        classifiers = [c.split("::", 1)[1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
        classifiers = [c for c in classifiers if c != "OSI Approved"]  # carries no license by itself
        files = dist_files(dist, LICENSE_FILE)
        info = classify(meta.get("License-Expression"), meta.get("License"), classifiers, hint_from_files(files))
        installed.append({"name": meta["Name"], "version": dist.version, **info, "files": files, "notices": dist_files(dist, NOTICE_FILE)})
    return installed, missing


def node_packages() -> list[dict]:
    pnpm = shutil.which("pnpm")
    if not pnpm:
        sys.exit("pnpm is required (corepack enable)")
    data = json.loads(subprocess.run([pnpm, "licenses", "list", "--prod", "--json"], cwd=FRONTEND, capture_output=True, text=True, check=True).stdout)
    out = []
    for group, entries in data.items():
        for entry in entries:
            for version, path in zip(entry["versions"], entry["paths"]):
                files, notices = [], []
                for f in sorted(Path(path).glob("*")) if Path(path).is_dir() else []:
                    if f.is_file() and LICENSE_FILE.search(f.name):
                        files.append((f.name, f.read_text("utf-8", errors="replace")))
                    elif f.is_file() and NOTICE_FILE.search(f.name):
                        notices.append((f.name, f.read_text("utf-8", errors="replace")))
                declared = entry.get("license") or group
                info = classify(None if declared in ("Unknown", "UNKNOWN") else declared if re.search(r"\b(AND|OR)\b|^[A-Za-z0-9.\-+]+$", declared) else None,
                                None if declared in ("Unknown", "UNKNOWN") else declared, [], hint_from_files(files))
                out.append({"name": entry["name"], "version": version, **info, "files": files, "notices": notices})
    return sorted(out, key=lambda p: (p["name"].lower(), p["version"]))


def table(rows: list[dict], extra: bool = True) -> list[str]:
    lines = ["| Package | Version | License |", "| --- | --- | --- |"]
    for p in rows:
        lines.append(f"| {p['name']} | {p['version']} | {p['label'].replace('|', '/')} |")
    return lines


def summary(title: str, rows: list[dict]) -> list[str]:
    by_label = Counter(p["label"] for p in rows)
    by_cat = Counter(p["severity"] for p in rows)
    lines = [f"### {title} ({len(rows)} packages)", "", "| Category | Packages |", "| --- | ---: |"]
    lines += [f"| {CATEGORY_NAMES[c]} | {by_cat[c]} |" for c in sorted(by_cat)]
    lines += ["", "| License | Packages |", "| --- | ---: |"]
    lines += [f"| {label.replace('|', '/')} | {n} |" for label, n in sorted(by_label.items(), key=lambda kv: (-kv[1], kv[0]))]
    return lines + [""]


def pick(rows: list[dict], name: str) -> dict | None:
    return next((p for p in rows if p["name"].lower().replace("_", "-") == name), None)


def special_sections(py: list[dict], js: list[dict], missing: list[dict]) -> list[str]:
    out = ["## Copyleft and special cases", ""]
    lgpl = [p for p in py + js if p["label"].startswith("LGPL")]
    if lgpl:
        out += ["### LGPL libraries", "",
                "These are used as unmodified libraries that are imported at run time (dynamic linking in the LGPL sense). Lakehouse Studio's own code is not derived from them.",
                "", *table(lgpl), "",
                "How a user can replace them: the packages are ordinary Python distributions in the environment that `uv sync` creates (`backend/.venv`). Install a modified or",
                "different build of the same package into that environment (`uv pip install --python backend/.venv/bin/python <path-or-version>`) and restart the platform;",
                "nothing is compiled into Lakehouse Studio's own files. If you distribute this product, keep the license texts of these packages with it (see `--texts-out` in",
                "`scripts/gen_third_party.py`), say that they are LGPL, and tell recipients where the source of the exact versions above can be obtained (their project pages, or PyPI source distributions).",
                "`psycopg-binary` and `psycopg2-binary` bundle compiled libraries (libpq and others) inside the wheel; those carry their own licenses, listed in the wheel's license files.",
                "`@img/sharp-libvips-*` (when listed) is the libvips image library, shipped as a separate prebuilt native library in its own npm package, which Next.js uses for image optimisation; replace it by installing a different build of that package.",
                ""]
    out += ["### litellm-enterprise (proprietary, excluded automatically)", "",
            "`litellm-enterprise` is published under a proprietary license, not an open-source one. The backend asks for `litellm[proxy]`, and that extra depends on it, so it is removed",
            "by an override in `backend/pyproject.toml`:", "",
            "```toml", "[tool.uv]", "override-dependencies = [\"litellm-enterprise ; sys_platform == 'never'\"]", "```", "",
            "The marker is never true, so `uv lock`, `uv sync` and `uv sync --frozen` never install it, on any platform. Any install path that uses the lock gets this; do not install the backend",
            "with plain `pip install` or `uv pip install litellm[proxy]`, which ignore the override. The check `backend/scripts/check_licensing.py` fails if the package is in the production lock,",
            "is installed or importable, or if any other proprietary or unknown-license package is installed. LiteLLM imports its enterprise modules inside `try` blocks, so the open-source proxy that the AI Gateway",
            "starts works without it. The enterprise-only features (SSO for the proxy admin UI, custom guardrail hooks, audit logs, team budgets in the proxy admin UI) are not used by Lakehouse Studio, which has its own.", "",
            "`litellm-proxy-extras` is a separate package with its own license; see its row in the tables below before you ship.", ""]
    other = [p for p in py + js if p["severity"] >= WEAK and p not in lgpl]
    weak = [p for p in other if p["severity"] == WEAK]
    strong = [p for p in other if p["severity"] == STRONG]
    prop = [p for p in other if p["severity"] == PROPRIETARY]
    if weak:
        out += ["### Weak copyleft (MPL, Artistic and similar)", "",
                "File-level or conditions-based licenses. MPL-2.0 requires that source files of the MPL component you modify stay under the MPL and that you make that source available when you distribute the component. Lakehouse Studio does not modify these packages.",
                "", *table(weak), ""]
    if strong:
        out += ["### Strong copyleft (GPL, AGPL and similar)", "", "Distributing a combined work that includes these may require releasing that work under the same license. Review each before you distribute, and remove it or obtain another license if that is not acceptable.", "", *table(strong), ""]
    else:
        out += ["### Strong copyleft (GPL, AGPL and similar)", "", "None found in the production dependencies by declared license. Declarations can be wrong or incomplete, see the next section.", ""]
    if prop:
        out += ["### Proprietary", "", *table(prop), ""]
    review = [p for p in py + js if p.get("review")]
    out += ["### Manual review", "", "Packages whose metadata is missing, not recognised, or contradicts itself. Nothing is assumed about them: check the project's own license text.", ""]
    if review:
        out += ["| Package | Version | Shown as | Why |", "| --- | --- | --- | --- |"]
        out += [f"| {p['name']} | {p['version']} | {p['label'].replace('|', '/')} | {p['review']}{'; ' + REVIEWED[p['name']] if p['name'] in REVIEWED else ''} |" for p in review]
        open_items = [p["name"] for p in review if p["name"] not in REVIEWED]
        out += ["", "Still needs a person: " + ", ".join(open_items) if open_items else "Every flag above has been read and resolved (see the last column); none still needs a person."]
    else:
        out += ["None."]
    out += [""]
    if missing:
        nv = [p for p in missing if p["name"].lower().startswith("nvidia") or p["name"].lower().startswith("cuda") or p["name"].lower() in ("triton",)]
        if nv:
            out += ["### GPU libraries (Linux only)", "",
                    "The lock file contains NVIDIA CUDA runtime wheels (names below) that the package manager installs on Linux only, usually through PyTorch. They are published under NVIDIA's own",
                    "license terms, which are not an OSI open-source license and restrict redistribution in ways you must read before you ship a Linux image. Their metadata is not installed on this machine,",
                    "so this file cannot state their license: UNKNOWN until you run the generator on Linux. If you do not need GPU support, install the CPU build of PyTorch to avoid them.", "",
                    ", ".join(f"`{p['name']}`" for p in nv), ""]
    if not any(p["name"].lower().startswith(("nvidia", "cuda", "triton")) for p in missing + py):
        out += ["### GPU libraries", "",
                "None. PyTorch (pulled in only by docling, for document intelligence) comes from the PyTorch CPU wheel index on Linux (`[tool.uv.sources]` in `backend/pyproject.toml`), so the NVIDIA CUDA runtime",
                "wheels and Triton are not in the lock and are not installed. `backend/scripts/check_licensing.py` fails if they come back. The CPU wheels are the same open-source PyTorch code; the",
                "`+cpu` local version appears only in the Linux lock entries. A GPU build would need the check and this section revisited.", ""]
    return out


def vendored_section() -> list[str]:
    out = ["## Vendored components", "",
           "Source files and data copied into this repository. They are not dependencies, so no package metadata lists them; they are declared by hand in `scripts/gen_third_party.py` (`VENDORED`).",
           "Each file keeps its upstream copyright notice in a header comment, and `scripts/add_headers.py` leaves it alone.", ""]
    for v in VENDORED:
        out += [f"### {v['name']} ({v['label']})", "", f"- Copyright: {v['copyright']}", f"- Source: {v['source']}", f"- Used for: {v['use']}",
                f"- Files: {', '.join(f'`{f}`' for f in v['files'])}", f"- Terms: {v['terms']}", "", "License text:", "", "```text", v["text"], "```", ""]
    return out


def build(py, missing, js) -> tuple[str, str]:
    lines = ["# Third-party licenses", "",
             "Lakehouse Studio is built on the work of the open-source community. We thank every maintainer and contributor of the projects listed here: without their generosity this product would not exist.", "",
             "Lakehouse Studio is built on open-source and other third-party software. This file lists each production dependency with the license it declares.",
             "It is generated by `scripts/gen_third_party.py` (run `make licenses`) from the dependency metadata of the installed environment; do not edit it by hand.",
             "Where metadata is missing it says UNKNOWN. This is an inventory, not legal advice or a license review.", "",
             f"Python packages: read from `backend/.venv` ({platform.system()} {platform.machine()}, Python {platform.python_version()}) against the production lock `backend/uv.lock`.",
             "JavaScript packages: `pnpm licenses list --prod` in `frontend/` (platform-specific native packages such as the image library differ per operating system, so regenerate on the platform you ship). Development-only tools (compilers, linters, type definitions, test helpers) are not shipped and are not listed.",
             "License names are normalised from the declared metadata (for example `MIT License` is shown as `MIT`); a license file inside the package is used only when it declares nothing else.", "",
             "## Summary", "", *summary("Python", py), *summary("JavaScript (production)", js),
             *special_sections(py, js, missing),
             *vendored_section(),
             "## Python packages", "", *table(py), ""]
    if missing:
        lines += ["### In the lock but not installed on this platform", "",
                  "No metadata is available here, so no license is stated (UNKNOWN). Run the generator on the platform you ship.", "",
                  "| Package | Locked version | License |", "| --- | --- | --- |", *[f"| {p['name']} | {p['version']} | UNKNOWN |" for p in missing], ""]
    lines += ["## JavaScript packages (production)", "", *table(js), "",
              "## Not covered", "",
              "Software that is downloaded or started at run time and is not part of these packages (for example JVM libraries for Spark and Delta, a Unity Catalog server, database binaries, machine-learning model weights, fonts or datasets fetched on demand) has its own licenses and is not listed here. Review those for the features you enable.", ""]
    meta = dict(line.split("=", 1) for line in (ROOT / ".copyright").read_text("utf-8").splitlines() if "=" in line and not line.startswith("#"))
    notice = ["Lakehouse Studio", f"Copyright (c) {meta['year']} {meta['owner']}", "",
              "Original core material is licensed under the Apache License, Version 2.0. See LICENSE.", "",
              "Lakehouse Studio is built on the work of the open-source community. We thank every maintainer and contributor of the projects listed here: without their generosity this product would not exist.", "",
              "Each component is covered by its own license. See THIRD_PARTY_LICENSES.linux-x86_64.md for Linux x86_64 and THIRD_PARTY_LICENSES.md for the default inventory.",
              "The notices below are the NOTICE files shipped inside those components, reproduced as their licenses require.", ""]
    seen = set()
    for kind, rows in (("Python", py), ("JavaScript", js)):
        for p in rows:
            for fname, text in p["notices"]:
                key = (p["name"], text.strip())
                if text.strip() and key not in seen:
                    seen.add(key)
                    notice += ["=" * 78, f"{p['name']} {p['version']} ({kind}, {p['label']}), {fname}", "=" * 78, text.strip(), ""]
    for v in VENDORED:
        notice += ["=" * 78, f"{v['name']} ({v.get('kind', 'JavaScript')}, {v['label']}, vendored {v.get('what', 'source')}), {', '.join(v['files'])}", "=" * 78, v["text"], "", v["terms"], ""]
    return "\n".join(lines).rstrip() + "\n", "\n".join(notice).rstrip() + "\n"


def texts(py, js) -> str:
    out = ["# Third-party license texts", "", "Every license, copying and notice file found inside the production dependencies, grouped by package. Generated by scripts/gen_third_party.py.", ""]
    for kind, rows in (("Python", py), ("JavaScript", js)):
        out += [f"## {kind}", ""]
        for p in rows:
            for fname, text in p["files"] + p["notices"]:
                out += [f"### {p['name']} {p['version']} ({p['label']}): {fname}", "", "```text", text.strip(), "```", ""]
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--check", action="store_true", help="exit 1 when THIRD_PARTY_LICENSES.md or NOTICE is out of date")
    ap.add_argument("--texts-out", help="also write all license texts to this file")
    args = ap.parse_args()
    venv_python = BACKEND / ".venv" / "bin" / "python"
    if Path(sys.prefix).resolve() != (BACKEND / ".venv").resolve():
        if not venv_python.exists():
            sys.exit("backend/.venv is missing: run `make install` first")
        return subprocess.call([str(venv_python), *sys.argv])
    py, missing = python_packages()
    js = node_packages()
    third, notice = build(py, missing, js)
    inventory = "THIRD_PARTY_LICENSES.linux-x86_64.md" if sys.platform == "linux" and platform.machine() == "x86_64" else "THIRD_PARTY_LICENSES.md"
    outputs = {inventory: third, "NOTICE": notice}
    license_text = (ROOT / "LICENSE").read_text("utf-8")
    for package in ("backend", "sdk"):
        outputs[f"{package}/LICENSE"] = license_text
        outputs[f"{package}/NOTICE"] = notice
    if args.check:
        stale = [n for n, text in outputs.items() if not (ROOT / n).exists() or (ROOT / n).read_text("utf-8") != text]
        print("out of date: " + ", ".join(stale) + " (run `make licenses`)" if stale else "third-party files are up to date")
        return 1 if stale else 0
    for name, text in outputs.items():
        (ROOT / name).write_text(text, "utf-8")
    if args.texts_out:
        target = Path(args.texts_out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(texts(py, js), "utf-8")
    unknown = [p for p in py + js if p.get("review") and p["name"] not in REVIEWED]
    print(f"{len(py)} Python and {len(js)} JavaScript packages; {len(missing)} locked but not installed here; {len(unknown)} need manual review")
    return 0


if __name__ == "__main__":
    sys.exit(main())
