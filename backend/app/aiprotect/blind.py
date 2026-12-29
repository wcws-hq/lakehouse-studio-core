# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Blind index: search over sealed text without storing it.

`blind_tokens(text)` turns text into ` tok tok tok ` (leading and trailing space): each distinct word, normalised (Unicode NFKC, lower case, split on every
non-alphanumeric character with underscores kept, words of fewer than MIN_WORD_CHARS characters dropped, at most MAX_TOKENS distinct words) becomes
HMAC-SHA256(workspace search key, word) hex, first TOKEN_HEX_CHARS characters. The string goes into the existing search column. `blind_query_terms(q)` gives the
tokens of the query words; the caller ANDs `col like '% tok %'` for each (the spaces make a token match a whole token only).

Tradeoff, stated plainly:
  * only whole-word equality works: no substring, prefix, fuzzy or phrase matching beyond "all of these words appear";
  * anyone who can read the database file AND the search key (a different file in the control directory) can test guesses for a word ("does a row contain
    'salary'?"), and the index reveals which rows share a word and how often a word occurs. Without the search key the tokens are random-looking;
  * the search key is per workspace, so the same word has different tokens in another environment;
  * it is deterministic on purpose, that is what makes it searchable.
The sealed text itself stays unreadable without the owner's authorization.
"""
import hashlib
import hmac
import re
import unicodedata

from app.aiprotect import keyring

MIN_WORD_CHARS = 2
MAX_TOKENS = 2000
MAX_QUERY_TERMS = 32  # more words than this in one search are ignored beyond the first MAX_QUERY_TERMS: it bounds the SQL
TOKEN_HEX_CHARS = 16
_WORD = re.compile(r"\w+")


def _words(text: str) -> list[str]:
    seen: dict[str, None] = {}
    for w in _WORD.findall(unicodedata.normalize("NFKC", text).lower()):
        if len(w) >= MIN_WORD_CHARS:
            seen.setdefault(w)
    return list(seen)


def _hmac(key: bytes, word: str) -> str:
    return hmac.new(key, word.encode(), hashlib.sha256).hexdigest()[:TOKEN_HEX_CHARS]


def blind_tokens(text: str | None) -> str:
    """` tok tok tok ` for the words of `text`; "" when there are none."""
    if not text:
        return ""
    words = _words(text)[:MAX_TOKENS]
    if not words:
        return ""
    key = keyring.active().search_key()
    return " " + " ".join(_hmac(key, w) for w in words) + " "


def blind_query_terms(q: str | None) -> list[str]:
    """The token of each word of a search query, for `like '% tok %'` terms joined with AND."""
    if not q:
        return []
    words = _words(q)[:MAX_QUERY_TERMS]
    if not words:
        return []
    key = keyring.active().search_key()
    return [_hmac(key, w) for w in words]
