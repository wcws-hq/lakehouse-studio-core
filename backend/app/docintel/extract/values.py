# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Reading typed values the way a document writes them: numbers, amounts with a currency, dates, yes/no words and enum labels.

Everything here is pure and never raises on bad input. A reader returns `None` plus a plain reason; the scanners (`find_numbers`, `find_amounts`,
`find_dates`) locate values inside running text for the rule extractor, and the "every reading" functions (`numbers_in`, `date_readings`) let the
grounding step check a value against text written in any common format. `schema.normalize` is the typed front door; this module is its vocabulary
(English, German, French, Spanish, Italian, Dutch and Portuguese month names and yes/no words, ISO 4217 codes and common symbols).
"""
import datetime
import html
import re
import unicodedata
from decimal import Decimal
from typing import NamedTuple

from rapidfuzz import fuzz, process

AMBIGUOUS_DATE = "ambiguous date order"

_WS = re.compile(r"\s+")
_QUOTES = {0x2018: "'", 0x2019: "'", 0x201C: '"', 0x201D: '"', 0x2013: "-", 0x2014: "-", 0x2212: "-"}
_LIGATURES = {0xFB00: "ff", 0xFB01: "fi", 0xFB02: "fl", 0xFB03: "ffi", 0xFB04: "ffl"}
_INVISIBLE = dict.fromkeys((0x00AD, 0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF))
_ENTITY = re.compile(r"&(?:#\d+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]{1,31});")


def truncate(text: str, n: int = 40) -> str:
    text = _WS.sub(" ", str(text)).strip()
    return text if len(text) <= n else text[: n - 1] + "..."


def fold(text: str) -> str:
    """Case, accent and spacing insensitive form used to compare labels, enum values and words."""
    s = unicodedata.normalize("NFKD", text).translate(_QUOTES)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return _WS.sub(" ", s.casefold()).strip()


def clean_text(text: str) -> str:
    """Text as a person would copy it: entities unescaped, ligatures and invisible characters resolved, whitespace collapsed."""
    s = _ENTITY.sub(lambda m: html.unescape(m.group(0)), text)
    s = unicodedata.normalize("NFC", s).translate({**_LIGATURES, **_INVISIBLE})
    return _WS.sub(" ", s).strip()


def humanize(name: str) -> str:
    """`invoice_number` and `invoiceNumber` become `Invoice number`."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name).replace("_", " ").strip()
    spaced = _WS.sub(" ", spaced)
    return spaced[:1].upper() + spaced[1:].lower() if spaced else spaced


# ====================================================================== numbers

_NUM = re.compile(r"(?<![\d.,])(?:\d{1,3}(?:[ \u00a0\u202f\u2009'\u2019.,]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?|[.,]\d+)(?!\d|[.,]\d)")
_GROUPING = " \u00a0\u202f\u2009'\u2019"
_SIGNS = "-+\u2212\u2013"
_COMMA_DECIMAL = frozenset("de fr es it nl pt ru pl cs sk sl hr sr bg ro hu fi sv da nb no nn tr uk el id vi lt lv et".split())


def find_numbers(text: str) -> list[tuple[int, int]]:
    """Spans of the numbers in `text`, widened to a leading sign, accounting parentheses `(12.00)` or a trailing minus `12.00-`."""
    out: list[tuple[int, int]] = []
    for m in _NUM.finditer(text):
        s, e = m.span()
        i = s
        while i > 0 and text[i - 1] == " ":
            i -= 1
        widened = False
        if i > 0 and text[i - 1] in _SIGNS and (i - 1 == 0 or not text[i - 2].isalnum()):
            s, widened = i - 1, True
        elif i > 0 and text[i - 1] == "(":
            j = e
            while j < len(text) and text[j] in " %":
                j += 1
            if j < len(text) and text[j] == ")":
                s, e, widened = i - 1, j + 1, True
        if not widened and e < len(text) and text[e] == "-" and (e + 1 == len(text) or not text[e + 1].isalnum()):
            e += 1
        out.append((s, e))
    return out


def number_readings(token: str, lang: str | None = None) -> list[float]:
    """Every plausible value of an unsigned numeric token, the most likely first. `1,234.56` and `1.234,56` have one reading; `1.234` has two
    (1.234 and 1234) and the language decides which comes first: a period groups thousands in German, French, Spanish and others, and marks decimals in English."""
    body = "".join(c for c in token.strip() if c not in _GROUPING)
    if not body or not all(c.isdigit() or c in ".," for c in body):
        return []
    dots, commas = body.count("."), body.count(",")
    try:
        if dots and commas:
            dec = "." if body.rfind(".") > body.rfind(",") else ","
            grp = "," if dec == "." else "."
            if body.count(dec) != 1 or body.rfind(grp) > body.rfind(dec):
                return []
            whole, frac = body.split(dec)
            if not _grouped(whole, grp):
                return []
            return [float(Decimal(whole.replace(grp, "") + "." + frac))]
        sep = "." if dots else "," if commas else None
        if sep is None:
            return [float(Decimal(body))]
        parts = body.split(sep)
        if len(parts) > 2:
            return [float(Decimal("".join(parts)))] if _grouped(body, sep) else []
        whole, frac = parts
        decimal = float(Decimal((whole or "0") + "." + frac))
        if len(frac) != 3 or not whole or len(whole) > 3 or whole.startswith("0"):
            return [decimal]
        grouped = float(Decimal(whole + frac))
        comma_decimal = (lang or "")[:2].lower() in _COMMA_DECIMAL
        if sep == ",":
            return [decimal, grouped] if comma_decimal else [grouped, decimal]
        return [grouped, decimal] if comma_decimal else [decimal, grouped]
    except ArithmeticError:
        return []


def _grouped(text: str, sep: str) -> bool:
    groups = text.split(sep)
    return 1 <= len(groups[0]) <= 3 and all(len(g) == 3 and g.isdigit() for g in groups[1:])


def read_number(span: str, lang: str | None = None) -> float | None:
    """The value of one span returned by `find_numbers` (sign and parentheses applied)."""
    s = span.strip()
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1].strip()
    if s and s[0] in _SIGNS:
        negative, s = negative or s[0] in "-\u2212\u2013", s[1:].strip()
    if s.endswith("-"):
        negative, s = True, s[:-1].strip()
    m = _NUM.search(s)
    if not m:
        return None
    readings = number_readings(m.group(0), lang)
    if not readings:
        return None
    return -readings[0] if negative else readings[0]


def parse_number(text: str, lang: str | None = None) -> tuple[float | None, str | None]:
    """(value, problem). Currency symbols, codes and percent signs around the number are ignored; two numbers in one text is a problem."""
    s = clean_text(text)
    spans = find_numbers(s)
    if not spans:
        return None, f"not a number: '{truncate(text)}'"
    if len(spans) > 1:
        return None, f"more than one number in '{truncate(text)}'"
    value = read_number(s[spans[0][0]:spans[0][1]], lang)
    if value is None:
        return None, f"not a number: '{truncate(text)}'"
    return value, None


def numbers_in(text: str) -> set[float]:
    """Absolute values of every number in `text` under every plausible reading, for checking a value against the document whatever format it used."""
    out: set[float] = set()
    for a, b in find_numbers(text):
        span = text[a:b]
        m = _NUM.search(span)
        if not m:
            continue
        token = m.group(0)
        for lang in (None, "de"):
            out.update(round(v, 9) for v in number_readings(token, lang))
        if any(c in token for c in " \u00a0\u202f\u2009"):  # "Qty 10 125.00" reads as one grouped token; the parts are numbers too
            for part in re.split(r"[ \u00a0\u202f\u2009]+", token):
                for lang in (None, "de"):
                    out.update(round(v, 9) for v in number_readings(part, lang))
    return out


# ====================================================================== currency

CURRENCY_CODES = frozenset("""AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN BZD CAD CDF CHF CLP CNY COP CRC CUP CVE CZK
DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT
LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR
SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VES VND VUV WST XAF XCD XOF XPF YER ZAR ZMW ZWG ZWL""".split())
# codes that are also ordinary words (ALL, TOP, PEN, CUP...) are only taken when written in capitals; these are taken in any case
_COMMON_CODES = frozenset("""EUR USD GBP JPY CHF CAD AUD NZD INR CNY SEK NOK DKK PLN BRL MXN CZK HUF RON TRY ZAR RUB KRW SGD HKD AED SAR ILS THB IDR MYR PHP""".split())

# symbol or word -> the currencies it can mean, most likely first. A schema's default currency settles a family: "$" with a default of CAD is CAD.
_DOLLARS = ("USD", "CAD", "AUD", "NZD", "MXN", "SGD", "HKD", "ARS", "CLP", "COP", "UYU")
_KRONER = ("SEK", "NOK", "DKK", "ISK")
_RUPEES = ("INR", "PKR", "LKR", "NPR", "MUR")
_POUNDS = ("GBP", "EGP", "LBP", "SYP", "FKP", "GIP", "SHP")
_PESOS = ("MXN", "ARS", "COP", "CLP", "PHP", "UYU")
_SYMBOLS: dict[str, tuple[str, ...]] = {
    "€": ("EUR",), "$": _DOLLARS, "£": _POUNDS, "¥": ("JPY", "CNY"), "\uffe5": ("JPY", "CNY"), "₹": ("INR",), "₩": ("KRW", "KPW"), "₽": ("RUB",), "₺": ("TRY",),
    "₴": ("UAH",), "₪": ("ILS",), "฿": ("THB",), "₫": ("VND",), "₱": ("PHP",), "₦": ("NGN",), "₡": ("CRC",), "₲": ("PYG",), "₸": ("KZT",), "₼": ("AZN",),
    "₾": ("GEL",), "zł": ("PLN",), "Kč": ("CZK",), "Ft": ("HUF",), "R$": ("BRL",), "US$": ("USD",), "C$": ("CAD",), "CA$": ("CAD",), "A$": ("AUD",),
    "AU$": ("AUD",), "NZ$": ("NZD",), "HK$": ("HKD",), "S$": ("SGD",), "SG$": ("SGD",), "MX$": ("MXN",), "Mex$": ("MXN",), "NT$": ("TWD",), "kr": _KRONER,
    "Kr": _KRONER, "Rs": _RUPEES, "lei": ("RON", "MDL"), "Fr": ("CHF",), "SFr": ("CHF",), "CN¥": ("CNY",), "元": ("CNY",), "円": ("JPY",), "руб": ("RUB",),
    "лв": ("BGN",), "RM": ("MYR",), "Rp": ("IDR",),
}
_NAMES: dict[str, tuple[str, ...]] = {
    "euro": ("EUR",), "euros": ("EUR",), "dollar": _DOLLARS, "dollars": _DOLLARS, "us dollar": ("USD",), "us dollars": ("USD",), "canadian dollar": ("CAD",),
    "canadian dollars": ("CAD",), "australian dollar": ("AUD",), "australian dollars": ("AUD",), "new zealand dollar": ("NZD",), "new zealand dollars": ("NZD",),
    "pound": _POUNDS, "pounds": _POUNDS, "pound sterling": ("GBP",), "pounds sterling": ("GBP",), "sterling": ("GBP",), "british pound": ("GBP",),
    "british pounds": ("GBP",), "yen": ("JPY",), "yuan": ("CNY",), "renminbi": ("CNY",), "rmb": ("CNY",), "rupee": _RUPEES, "rupees": _RUPEES,
    "franc": ("CHF",), "francs": ("CHF",), "franken": ("CHF",), "swiss franc": ("CHF",), "swiss francs": ("CHF",), "krona": ("SEK",), "kronor": ("SEK",),
    "krone": ("NOK", "DKK"), "kroner": ("NOK", "DKK"), "kronen": ("NOK", "DKK"), "zloty": ("PLN",), "zlotys": ("PLN",), "real": ("BRL",), "reais": ("BRL",),
    "rand": ("ZAR",), "peso": _PESOS, "pesos": _PESOS,
}


class _Cur(NamedTuple):
    start: int
    end: int
    family: tuple[str, ...]
    explicit: bool  # an ISO code, which beats a symbol or a word


def _alpha(token: str) -> bool:
    return any(c.isalpha() for c in token)


_SYMBOL_RE = re.compile("|".join((r"(?<![A-Za-z])" + re.escape(t) + r"\.?(?![A-Za-z])") if _alpha(t) else re.escape(t) for t in sorted(_SYMBOLS, key=len, reverse=True)))
_NAME_RE = re.compile(r"(?<![A-Za-z])(" + "|".join(sorted((re.escape(n) for n in _NAMES), key=len, reverse=True)) + r")(?![A-Za-z])", re.IGNORECASE)
_CODE_RE = re.compile(r"(?<![A-Za-z])[A-Za-z]{3}(?![A-Za-z])")


def _currency_tokens(text: str) -> list[_Cur]:
    found: list[_Cur] = []
    for m in _CODE_RE.finditer(text):
        up = m.group(0).upper()
        if up in CURRENCY_CODES and (m.group(0).isupper() or up in _COMMON_CODES):
            found.append(_Cur(m.start(), m.end(), (up,), True))
    for m in _SYMBOL_RE.finditer(text):
        found.append(_Cur(m.start(), m.end(), _SYMBOLS[m.group(0).rstrip(".")], False))
    for m in _NAME_RE.finditer(text):
        found.append(_Cur(m.start(), m.end(), _NAMES[m.group(0).lower()], False))
    found.sort(key=lambda t: (t.start, -(t.end - t.start)))
    out: list[_Cur] = []
    for t in found:
        if not out or t.start >= out[-1].end:
            out.append(t)
    return out


def detect_currency(text: str, default: str | None = None) -> str | None:
    """The ISO 4217 code a text states through a code, a symbol or a word; `default` settles symbols shared by several currencies."""
    tokens = _currency_tokens(text)
    if not tokens:
        return None
    pick = next((t for t in tokens if t.explicit), tokens[0])
    return default if default and default in pick.family else pick.family[0]


def find_amounts(text: str) -> list[tuple[int, int]]:
    """Spans of the numbers in `text`, each widened to the currency symbol, code or word written right next to it."""
    tokens = _currency_tokens(text)
    out: list[tuple[int, int]] = []
    for a, b in find_numbers(text):
        if text[b:].lstrip(" )").startswith("%"):  # a rate such as 19% is not an amount
            continue
        left = next((t for t in reversed(tokens) if t.end <= a and not text[t.end:a].strip() and a - t.end <= 1), None)
        right = next((t for t in tokens if t.start >= b and not text[b:t.start].strip() and t.start - b <= 1), None)
        out.append((left.start if left else a, right.end if (right and not left) else b))
    return out


def parse_amount(text: str, default: str | None = None, lang: str | None = None) -> tuple[float | None, str | None, str | None]:
    """(amount, currency, problem) from text such as `EUR 1.344,70`, `$ 12` or `(12.00) USD`."""
    s = clean_text(text)
    spans = find_numbers(s)
    if not spans:
        return None, None, f"no amount found in '{truncate(text)}'"
    if len(spans) > 1:
        return None, None, f"more than one amount in '{truncate(text)}'"
    a, b = spans[0]
    value = read_number(s[a:b], lang)
    if value is None:
        return None, None, f"no amount found in '{truncate(text)}'"
    return value, detect_currency(s[:a] + " " + s[b:], default) or default, None


# ====================================================================== dates

_MONTH_WORDS: dict[int, str] = {
    1: "january januar jänner januari janvier enero gennaio janeiro jan janv ene gen",
    2: "february februar février fevrier febrero febbraio fevereiro feb févr fevr fev",
    3: "march märz maerz mars marzo maart março marco mar mär mrz mrt",
    4: "april avril abril aprile apr avr abr",
    5: "may mai mayo maggio mei maio mag",
    6: "june juni juin junio giugno junho jun giu",
    7: "july juli juillet julio luglio julho jul juil lug",
    8: "august août aout agosto augustus ago aug",
    9: "september septembre septiembre setiembre settembre setembro sep sept sett set",
    10: "october oktober octobre octubre ottobre outubro oct okt ott out",
    11: "november novembre noviembre novembro nov",
    12: "december dezember décembre diciembre dicembre dezembro dec dez déc dic",
}
_MONTH_INDEX: dict[str, int] = {fold(w): n for n, words in _MONTH_WORDS.items() for w in words.split()}
_MONTH_RE = re.compile(r"(?<![a-z])(" + "|".join(sorted(_MONTH_INDEX, key=len, reverse=True)) + r")(?![a-z])")
_MONTH_ALT = "|".join(sorted({w for words in _MONTH_WORDS.values() for w in words.split()} | set(_MONTH_INDEX), key=len, reverse=True))
_WEEKDAYS = """monday tuesday wednesday thursday friday saturday sunday mon tue tues wed thu thur thurs fri sat sun montag dienstag mittwoch donnerstag freitag
samstag sonnabend sonntag mo di mi do fr sa so lundi mardi mercredi jeudi vendredi samedi dimanche lun mer jeu ven sam dim lunes martes miercoles jueves viernes
sabado domingo mie jue vie sab dom lunedi martedi mercoledi giovedi venerdi sabato domenica gio maandag dinsdag woensdag donderdag vrijdag zaterdag zondag ma wo vr
za zo segunda terca quarta quinta sexta seg ter qua qui sex""".split()
_WEEKDAY_LEAD = re.compile(r"^(?:" + "|".join(sorted(_WEEKDAYS, key=len, reverse=True)) + r")(?:-feira)?\.?,?\s+")
_ORDINAL = re.compile(r"(?<=\d)(?:st|nd|rd|th|er|o|a)(?![a-z0-9])")
_TIME = re.compile(r"(?:(?<=\d)[Tt]|(?<![\d:.]))\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:\s*[ap]\.?m\.?)?(?:\s*(?:z|utc|gmt)\b|\s*[+-]\d{2}(?::?\d{2})?)?", re.IGNORECASE)
_NUMERIC_DATE = re.compile(r"(?<![\d.,/\-])(?:\d{4}[./\-]\d{1,2}[./\-]\d{1,2}|\d{1,2}[./\-]\d{1,2}[./\-](?:\d{4}|\d{2}))(?!\d)")
_TEXT_DATE_DMY = re.compile(r"(?<!\d)\d{1,2}(?:st|nd|rd|th|er|º|ª|\.)?\s*(?:of\s+|de\s+|del\s+|di\s+)?(?:" + _MONTH_ALT + r")\.?,?\s*(?:de\s+|del\s+|of\s+)?\d{2,4}(?!\d)", re.IGNORECASE)
_TEXT_DATE_MDY = re.compile(r"(?<![A-Za-zÀ-ÿ])(?:" + _MONTH_ALT + r")\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{2,4}(?!\d)", re.IGNORECASE)


def _year(token: str) -> int | None:
    if len(token) == 4:
        return int(token)
    if len(token) == 2:
        y = int(token)
        return 2000 + y if y <= 68 else 1900 + y
    return None


def _make(y: int | None, m: int, d: int) -> datetime.date | None:
    if y is None:
        return None
    try:
        return datetime.date(y, m, d)
    except ValueError:
        return None


def _readings(text: str, order: str) -> tuple[list[datetime.date], bool, str | None]:
    """(valid dates best first, whether the order was a guess between several, problem). `order` is DMY, MDY, YMD, auto, or any (every reading)."""
    s = clean_text(text)
    if not s:
        return [], False, None
    s = _TIME.sub(" ", s)
    f = _ORDINAL.sub("", _WEEKDAY_LEAD.sub("", fold(s)))
    bad = f"not a valid date: '{truncate(text)}'"
    month = _MONTH_RE.search(f)
    if month:
        rest = f[: month.start()] + " " + f[month.end():]
        nums = re.findall(r"\d+", rest)
        if len(nums) == 1:
            return [], False, f"the date has no day or no year: '{truncate(text)}'"
        if len(nums) != 2:
            return [], False, bad
        four = [n for n in nums if len(n) == 4]
        if len(four) == 2:
            return [], False, bad
        if len(four) == 1:
            year_tok = four[0]
            day_tok = nums[1] if nums[0] == year_tok else nums[0]
        else:
            day_tok, year_tok = nums
        d = _make(_year(year_tok), _MONTH_INDEX[month.group(1)], int(day_tok))
        return ([d] if d else []), False, None if d else bad
    nums = re.findall(r"\d+", f)
    if len(nums) == 1 and len(nums[0]) == 8:
        n = nums[0]
        nums = [n[:4], n[4:6], n[6:]] if n[:2] in ("19", "20") else [n[:2], n[2:4], n[4:]]
    if len(nums) != 3:
        return [], False, bad
    a, b, c = nums
    if len(a) == 4 or order == "YMD":
        y = _year(a)
        got = [x for x in (_make(y, int(b), int(c)), _make(y, int(c), int(b))) if x]
        return got[:1] if order != "any" else got, False, None if got else bad
    ia, ib = int(a), int(b)
    y = _year(c)
    dmy, mdy = _make(y, ib, ia), _make(y, ia, ib)
    if order == "DMY":
        prefs = [dmy, mdy]
    elif order == "MDY":
        prefs = [mdy, dmy]
    elif order == "any":
        prefs = [dmy, mdy]
    elif ia > 12:
        prefs = [dmy]
    elif ib > 12:
        prefs = [mdy]
    else:
        prefs = [dmy, mdy]
    got = []
    for d in prefs:
        if d and d not in got:
            got.append(d)
    if not got:
        return [], False, bad
    guessed = order == "auto" and len(got) > 1
    return (got if order == "any" else got[:1]), guessed, None


def parse_date(text: str, order: str = "auto") -> tuple[str | None, list[str]]:
    """(ISO date, messages). Numeric dates follow `order` (DMY, MDY, YMD or auto). With `auto`, a part above 12 decides; when both readings are possible the
    day-first reading is returned together with the message `ambiguous date order`. Two-digit years run from 1969 to 2068."""
    got, guessed, problem = _readings(text, order)
    if not got:
        return None, [problem] if problem else []
    return got[0].isoformat(), [AMBIGUOUS_DATE] if guessed else []


def date_readings(text: str) -> set[str]:
    """Every ISO date `text` can mean (both day-first and month-first for numeric dates)."""
    return {d.isoformat() for d in _readings(text, "any")[0]}


def find_dates(text: str) -> list[tuple[int, int]]:
    """Spans of date-like text: `2026-03-14`, `14.03.2026`, `03/14/26`, `14. März 2026`, `March 14, 2026`, `14th of March 2026`."""
    spans: list[tuple[int, int]] = []
    for rx in (_NUMERIC_DATE, _TEXT_DATE_DMY, _TEXT_DATE_MDY):
        spans.extend(m.span() for m in rx.finditer(text))
    spans.sort(key=lambda x: (x[0], -(x[1] - x[0])))
    out: list[tuple[int, int]] = []
    for s, e in spans:
        if not out or s >= out[-1][1]:
            out.append((s, e))
    return out


def dates_in(text: str) -> set[str]:
    out: set[str] = set()
    for a, b in find_dates(text):
        out |= date_readings(text[a:b])
    return out


# ====================================================================== yes / no and enums

_TRUE = frozenset(("true yes y t 1 on j ja wahr oui vrai si vero sim verdadeiro verdadero waar x checked \u2713 \u2714 \u2611 \u2612").split())
_FALSE = frozenset(("false no n f 0 off nein falsch non faux nee onwaar nao falso unchecked \u2610 \u2717 \u2718 \u2715").split())
_ABSENT = frozenset(("", "n/a", "na", "none", "null", "nil", "-", "--", "unknown", "not available", "not applicable", "k.a.", "n.v.t."))


def is_absent(text: str) -> bool:
    """Words that mean 'there is no value' (a model often answers N/A instead of null)."""
    return fold(text) in _ABSENT or not re.search(r"\w", text)


def parse_bool(text: str) -> bool | None:
    """True or False for yes/no words in English, German, French, Spanish, Italian, Dutch and Portuguese, `1`/`0` and check marks; None otherwise."""
    key = fold(text).strip(" .!")
    if key in _TRUE:
        return True
    if key in _FALSE:
        return False
    return None


def _enum_key(s: str) -> str:
    return re.sub(r"[\W_]+", " ", fold(s)).strip()


def match_enum(text: str, choices: list[str]) -> str | None:
    """The allowed value `text` means: equal ignoring case, accents, spacing and `_`/`-`, else the one clear fuzzy match (similarity 90 or more)."""
    key = _enum_key(text)
    if not key:
        return None
    keys = [_enum_key(c) for c in choices]
    for k, c in zip(keys, choices):
        if k == key:
            return c
    best = process.extract(key, keys, scorer=fuzz.ratio, limit=2, score_cutoff=90)
    if best and (len(best) == 1 or best[0][1] > best[1][1]):
        return choices[best[0][2]]
    return None
