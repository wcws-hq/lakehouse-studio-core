# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Password strength estimate that runs entirely offline (nothing is sent anywhere).

A small zxcvbn-style estimator: the password is cut into the cheapest chain of guessable pieces (a word from the common-password list or
a short list of everyday words, a keyboard walk, a run such as abc or 987, a repeated block, a year) and plain characters, and the cost of
each piece in bits adds up. The result is a score from 0 to 4. The list of very common passwords lives in `common_passwords.txt` next to
this file; a password on it (after lower-casing and undoing common letter swaps) is refused outright.

Optional breach check (`breach_count`): the k-anonymity range lookup of Have I Been Pwned (only the first five characters of the SHA-1
hash leave the server). It runs only when the account turns it on, and any network problem counts as "unknown", never as a failure.
"""
import hashlib
import math
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx

LABELS = ("Very weak", "Weak", "Fair", "Good", "Strong")
MIN_OK_SCORE = 2
_LEET = str.maketrans({"@": "a", "4": "a", "8": "b", "3": "e", "6": "g", "1": "l", "!": "i", "0": "o", "$": "s", "5": "s", "7": "t", "+": "t", "2": "z"})
_ROWS = ("1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm", "azertyuiop", "qsdfghjklm")
_WORDS = (
    "the be to of and a in that have it for not on with he as you do at this but his by from they we say her she or an will my one all would there their what so up "
    "out if about who get which go me when make can like time no just him know take people into year your good some could them see other than then now look only "
    "come its over think also back after use two how our work first well way even new want because any these give day most us love correct horse battery staple "
    "apple orange banana purple yellow green blue red black white silver golden river mountain ocean forest garden window door table chair house home family "
    "friend school student teacher doctor engineer manager office company data lake store stream query table cloud server secret access login admin user "
    "winter summer spring autumn monday tuesday wednesday thursday friday saturday sunday january february march april june july august september october "
    "november december music movie game player soccer football baseball hockey tennis dragon tiger lion eagle shadow thunder lightning rocket planet star moon sun "
    "coffee pizza burger cookie cheese sugar honey butter bread monkey banana turtle rabbit panda wolf bear fox horse sheep happy lucky smile dream magic power "
    "super great little big small fast slow hard soft light dark cold hot sweet crazy lazy angry brave quiet loud money bank gold diamond ruby pearl crystal "
    "freedom justice master hunter killer ninja pirate knight wizard queen king prince princess hero angel devil ghost spirit sword shield arrow fire water earth "
    "wind snow rain storm cloud sky ocean beach island bridge castle tower road street city town village country world space galaxy"
).split()
_WORD_RANK = {w: i + 1 for i, w in enumerate(dict.fromkeys(_WORDS))}


@lru_cache(maxsize=1)
def common_passwords() -> frozenset[str]:
    text = (Path(__file__).with_name("common_passwords.txt")).read_text(encoding="utf-8")
    return frozenset(line.strip().lower() for line in text.splitlines() if line.strip())


@lru_cache(maxsize=1)
def _common_rank() -> dict[str, int]:
    return {w: i + 1 for i, w in enumerate(sorted(common_passwords(), key=lambda w: (len(w), w)))}


def is_common(password: str) -> bool:
    """On the common-password list, also after lower-casing, undoing letter swaps (p@ssw0rd) and dropping a short tail of digits or symbols."""
    low = password.lower()
    candidates = {low, low.translate(_LEET), low.rstrip("0123456789!@#$%^&*._-"), low.translate(_LEET).rstrip("0123456789!@#$%^&*._-")}
    common = common_passwords()
    return any(c and c in common for c in candidates)


def _pool(password: str) -> int:
    pool = 0
    pool += 26 if re.search(r"[a-z]", password) else 0
    pool += 26 if re.search(r"[A-Z]", password) else 0
    pool += 10 if re.search(r"\d", password) else 0
    pool += 33 if re.search(r"[^A-Za-z0-9]", password) else 0
    return max(pool, 10)


def _walk_len(low: str, i: int) -> int:
    """Length of the keyboard walk starting at i (adjacent keys of one row, either direction); 0 when shorter than 4."""
    best = 0
    for row in _ROWS:
        for step in (1, -1):
            j = row.find(low[i])
            if j < 0:
                continue
            n = 1
            while i + n < len(low) and 0 <= j + step * n < len(row) and low[i + n] == row[j + step * n]:
                n += 1
            best = max(best, n)
    return best if best >= 4 else 0


def _sequence_len(low: str, i: int) -> int:
    """Length of a run whose character codes step by the same amount (abc, 987, 2468), at least 3."""
    if i + 2 >= len(low):
        return 0
    step = ord(low[i + 1]) - ord(low[i])
    if step == 0 or abs(step) > 2:
        return 0
    n = 2
    while i + n < len(low) and ord(low[i + n]) - ord(low[i + n - 1]) == step:
        n += 1
    return n if n >= 3 else 0


def estimate_bits(password: str) -> float:
    """Cheapest chain of guessable pieces, in bits. Plain characters cost log2 of the character pool the password draws on."""
    low = password.lower()
    leet = low.translate(_LEET)
    n = len(password)
    per_char = math.log2(_pool(password))
    best = [0.0] + [math.inf] * n
    for i in range(n):
        if best[i] == math.inf:
            continue
        best[i + 1] = min(best[i + 1], best[i] + per_char)  # one plain character
        for j in range(i + 3, min(n, i + 16) + 1):
            piece, swapped = low[i:j], leet[i:j]
            ranks = [r for r in (_WORD_RANK.get(piece), _WORD_RANK.get(swapped), _common_rank().get(piece), _common_rank().get(swapped)) if r]
            if ranks:
                variant = 0.0 if password[i:j] in (piece, piece.capitalize()) else 2.0  # unusual capitals or swapped letters
                best[j] = min(best[j], best[i] + math.log2(min(ranks) + 1) + 1.0 + variant)
            if re.fullmatch(r"(19|20)\d\d", piece):
                best[j] = min(best[j], best[i] + 7.0)
            half = len(piece) // 2
            if len(piece) >= 4 and len(piece) % 2 == 0 and piece[:half] == piece[half:]:  # a block typed twice
                best[j] = min(best[j], best[i] + per_char * half * 0.4 + 2.0)
        if len(set(low[i:i + 3])) == 1 and i + 3 <= n:  # the same character three or more times
            m = 3
            while i + m < n and low[i + m] == low[i]:
                m += 1
            best[i + m] = min(best[i + m], best[i] + per_char + math.log2(m) + 1)
        seq = _sequence_len(low, i)
        if seq:
            best[i + seq] = min(best[i + seq], best[i] + 4 + math.log2(seq) + 2)
        walk = _walk_len(low, i)
        if walk:
            best[i + walk] = min(best[i + walk], best[i] + 6 + math.log2(walk) * 2)
    return best[n]


def score_for(bits: float) -> int:
    return 0 if bits < 28 else 1 if bits < 36 else 2 if bits < 50 else 3 if bits < 64 else 4


def mentions(password: str, *identity: str) -> str | None:
    """The part of the person's own name or email the password contains (4+ characters), else None."""
    low = password.lower()
    for item in identity:
        for part in re.split(r"[^a-z0-9]+", (item or "").lower()):
            if len(part) >= 4 and part in low:
                return part
    return None


def evaluate(password: str, *identity: str) -> dict[str, Any]:
    """Score, label and the reasons a password is weak. `ok` here only reflects strength; the account's length, complexity and history rules are
    applied by `passwords.problems`."""
    common = is_common(password)
    bits = estimate_bits(password) if password else 0.0
    own = mentions(password, *identity)
    score = 0 if common else score_for(bits)
    if own:
        score = min(score, 1)
    suggestions: list[str] = []
    problems: list[str] = []
    if common:
        problems.append("This is one of the most common passwords")
    if own:
        problems.append("Do not use your name or email address in the password")
    if score < MIN_OK_SCORE and not common and not own:
        problems.append("This password is too easy to guess")
    if score < 3:
        suggestions.append("Use a few unrelated words, or a longer phrase")
    if re.search(r"(.)\1\1", password.lower()) or any(_sequence_len(password.lower(), i) for i in range(len(password))):
        suggestions.append("Avoid repeated characters and runs such as abc or 123")
    return {"score": score, "label": LABELS[score], "bits": round(bits, 1), "problems": problems, "suggestions": suggestions[:3]}


def breach_count(password: str, timeout: float = 3.0) -> int | None:
    """How often the password appears in known breaches, or None when the lookup could not be made. Only the first five hex characters of the SHA-1 hash are sent."""
    digest = hashlib.sha1(password.encode("utf-8", "surrogatepass"), usedforsecurity=False).hexdigest().upper()  # noqa: S324 - the range API is defined over SHA-1
    prefix, rest = digest[:5], digest[5:]
    try:
        r = httpx.get(f"https://api.pwnedpasswords.com/range/{prefix}", headers={"Add-Padding": "true", "User-Agent": "lakehouse-studio"}, timeout=timeout)
        r.raise_for_status()
    except httpx.HTTPError:
        return None
    for line in r.text.splitlines():
        suffix, _, count = line.partition(":")
        if suffix.strip() == rest:
            return int(count) if count.strip().isdigit() else 1
    return 0
