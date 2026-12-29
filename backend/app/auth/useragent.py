# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""A short, location-free description of a browser from its User-Agent header ("Chrome on macOS"). Only used to tell a person's own sessions apart."""
import re

_BROWSERS = (("Edge", r"Edg(?:e|A|iOS)?/"), ("Opera", r"OPR/|Opera"), ("Firefox", r"Firefox/|FxiOS/"), ("Chrome", r"Chrome/|CriOS/"), ("Safari", r"Safari/"))
_SYSTEMS = (("iOS", r"iPhone|iPad|iPod"), ("Android", r"Android"), ("Windows", r"Windows"), ("macOS", r"Mac OS X|Macintosh"), ("ChromeOS", r"CrOS"), ("Linux", r"Linux|X11"))


def summarize(user_agent: str | None) -> dict[str, str]:
    ua = (user_agent or "")[:300]
    browser = next((name for name, pat in _BROWSERS if re.search(pat, ua)), "")
    system = next((name for name, pat in _SYSTEMS if re.search(pat, ua)), "")
    if not browser and re.search(r"curl|python|httpx|requests|go-http|node", ua, re.I):
        browser = "Command line client"
    label = f"{browser} on {system}" if browser and system else browser or system or "Unknown device"
    return {"browser": browser or "Unknown browser", "os": system or "Unknown system", "label": label}
