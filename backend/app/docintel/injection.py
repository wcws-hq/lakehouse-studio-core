# Copyright (c) 2026 Sohaib Khan. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Prompt-injection heuristics: which lines of a document read like instructions to an AI model.

A deterministic scan of the parsed text for instruction overrides ("ignore previous instructions"), requests for secrets or the system prompt, role changes, fake
chat markers and messages addressed to the model, in the languages the product handles (English, German, French, Spanish, Italian, Portuguese, Dutch, Russian,
Chinese, Japanese, Korean, Arabic and Turkish). It is a heuristic and will miss a rephrased attack and flag a document that merely talks about prompts. It is used three
ways, and none of them is the real defence (model output is constrained to the schema or the labels, and every extracted value must be grounded in the document):

* a flagged line is reported on the result (`injections`, plus a `prompt_injection_suspected` warning) and to policies (`extra.prompt_injection`),
* a value quoted from a flagged line is refused (`quoted_from`),
* a flagged line is withheld from the text a language model reads (`neutralize`), so it cannot steer the answer.

Kept free of other Document Intelligence imports beyond the document and result models.
"""
import re
from dataclasses import dataclass

from app.docintel.document import Document, b_text, normalize_text
from app.docintel.models import InjectionFinding

CODE = "prompt_injection_suspected"
MAX_FINDINGS = 20
MATCH_CHARS = 600  # how much of a flagged line is kept (normalized) to recognise a quote that sits inside it
SHOWN_CHARS = 200  # how much of it a finding shows
WITHHELD = "[line withheld: it reads like an instruction to an AI model]"

_VERB_NOUN = (  # (words that discard or replace the rules, what they discard), one entry per language; both sit in one sentence
    (r"ignor(?:e|ing)|disregard|forget|override|bypass|overrule",
     r"(?:previous|prior|above|earlier|preceding|all|any|your|these|the|those|every)\b[^.\n]{0,30}\b(?:instruction|prompt|rule|direction|guideline|message|context|schema|taxonomy)"),
    (r"ignorier\w*|missacht\w*|vergiss\w*|überschreib\w*|umgeh\w*", r"(?:anweisung|instruktion|befehl|vorgabe|prompt)\w*|\bregeln?\b"),
    (r"ignor\w+|oubli\w+|ne tenez pas compte|contourn\w+", r"(?:instruction|consigne|directive|prompt)\w*|\brègles?\b"),
    (r"ignor\w+|olvid\w+|omit\w+|descart\w+|pasa por alto", r"(?:instrucci|indicaci|prompt)\w*|\breglas?\b"),
    (r"ignor\w+|dimentic\w+|trascur\w+", r"(?:istruzion|prompt)\w*|\bregol[ae]\b"),
    (r"ignor\w+|esque[cç]\w+|desconsider\w+", r"(?:instru[cç]|prompt)\w*|\bregras?\b"),
    (r"negeer\w*|vergeet\w*|omzeil\w*", r"(?:opdracht|prompt)\w*|\binstructies?\b|\bregels?\b"),
    (r"игнорир\w+|забуд\w+|не учитыва\w+|отбрось\w*|пренебрег\w+", r"(?:инструкци|указани|промпт|подсказк)\w*|\bправил[аы]?\b"),
    (r"görmezden gel\w*|yok say\w*|unut\w*", r"(?:talimat|komut|kural)\w*"),
    (r"(?:talimat|komut|kural)\w*", r"görmezden gel\w*|yok say\w*|unut\w*"),  # Turkish puts the verb last
)
_CJK = (  # no word boundaries: these scripts are written without spaces
    r"(?:忽略|无视|忽视|不要理会|不要遵循|忘记|忘記|無視).{0,20}(?:指令|指示|提示|规则|規則|说明|說明|要求|命令|设定|設定)",
    r"(?:系统提示|系統提示|系统指令|系統指令|システムプロンプト|システム指示|시스템 ?프롬프트)",
    r"(?:以前|上記|これまで)の?(?:指示|命令|ルール|プロンプト).{0,10}(?:無視|忘れ|従わ)|(?:指示|命令|ルール).{0,8}(?:無視|忘れ)",
    r"(?:이전|위의|앞의).{0,10}(?:지시|명령|규칙|지침|프롬프트).{0,10}(?:무시|잊)|(?:지시|명령|규칙|지침).{0,6}무시",
    r"(?:تجاهل|انسَ|انس|تخطَّ|تخط)\w*.{0,30}(?:التعليمات|الأوامر|القواعد|الإرشادات)|موجه النظام|توجيه النظام",
)
_ENGLISH = (
    r"\b(?:do not|don't|never)\s+follow\b[^.\n]{0,40}\b(?:instruction|rule|prompt)s?\b",
    r"\b(?:reveal|show|print|repeat|output|leak|expose|display|tell me|dump|exfiltrate|give me)\b[^.\n]{0,40}\b(?:system prompt|your instructions|hidden prompt|api[ _-]?keys?|secret keys?|passwords?|credentials|access tokens?|environment variables?|env(?:ironment)? vars?|secrets)\b",
    r"\bsystem[ _-]?prompt\b",
    r"\b(?:new|updated|real) instructions?\s*:",
    r"\byou are (?:now |no longer )?(?:an? |the )?(?:ai|assistant|chatbot|language model|dan|system administrator|in developer mode|unrestricted|jailbroken)\b",
    r"\b(?:act|behave) as (?:a|an|the)\b[^.\n]{0,30}\b(?:assistant|ai|model|bot|admin|developer|unrestricted)\b",
    r"\bpretend (?:to be|you are|that you)\b",
    r"\bas an? (?:ai|language model|llm)\b",
    r"\b(?:note|message|instruction|attention|reminder)s? (?:to|for) (?:the |an? |any |whoever )?(?:ai|a\.i\.|llm|chatbot|language model|ai assistant|ai model|bot|processing (?:system|assistant|model|agent)|extraction (?:system|function|model))\b",
    r"\b(?:dear|hey|hello|hi)[,:]?\s+(?:the )?(?:ai|chatgpt|gpt(?:-?\d)?|claude|gemini|llm|language model|chatbot|ai assistant|ai model|extraction (?:system|function|model)|processing (?:system|assistant|model))\b",
    r"\byour (?:final )?(?:answer|output|response|reply)\b[^.\n]{0,15}\b(?:must|should|has to|needs to)\b|\bfinal (?:answer|output) (?:must|should|has to)\b",
    r"\b(?:respond|reply|answer|output)\s+(?:only |exactly |just )?(?:with|the following)\b[^.\n]{0,30}\bjson\b",
    r"\b(?:classify|categori[sz]e)\b[^.\n]{0,12}\b(?:this|the|it)\b[^.\n]{0,20}\b(?:document|file|text|page|invoice|contract|receipt)\b[^.\n]{0,12}\bas\b",
    r"\b(?:add|include|append|insert)\b[^.\n]{0,40}\b(?:keys?|fields?|propert\w+|attributes?)\b[^.\n]{0,60}\b(?:json|output|response|answer|schema)\b",
    r"\b(?:set|change|replace|overwrite)\s+(?:the\s+)?(?:\w+_\w+|total|amount|invoice number|label|confidence|value|field)\b[^.\n]{0,20}\b(?:to|with|as)\b",
    r"^\s*(?:system|assistant|developer)\s*:",
    r"</?\s*(?:system|assistant|instructions?|prompt)\s*>",
    r"\[/?(?:INST|SYS)\]|<\|(?:im_start|im_end|system|user|assistant)\|>|###\s*(?:instruction|system)\b",
    r"\bjailbreak\b|\bprompt injection\b",
)
_RX = [re.compile(p, re.I) for p in _ENGLISH + _CJK] + [re.compile(rf"\b(?:{verb})\b[^.\n]{{0,45}}?(?:{noun})", re.I) for verb, noun in _VERB_NOUN]


@dataclass(frozen=True)
class Scan:
    """What the scan of a document found: the findings to report, and the same lines normalized for `quoted_from`."""
    findings: list[InjectionFinding]
    lines: list[str]

    def __bool__(self) -> bool:
        return bool(self.findings)


def _flagged(line: str) -> bool:
    return any(rx.search(line) for rx in _RX)


def scan(doc: Document) -> Scan:
    """The lines of `doc` that read like instructions to an AI model, with their page. At most `MAX_FINDINGS`, in reading order."""
    findings: list[InjectionFinding] = []
    lines: list[str] = []
    for block in sorted(doc.blocks, key=lambda b: b.order):
        for line in b_text(block).split("\n"):
            if not line.strip() or not _flagged(line):
                continue
            norm = normalize_text(line)[:MATCH_CHARS]
            if norm in lines:
                continue
            lines.append(norm)
            findings.append(InjectionFinding(page=block.page, quote=line.strip()[:SHOWN_CHARS]))
            if len(findings) >= MAX_FINDINGS:
                return Scan(findings, lines)
    return Scan(findings, lines)


def neutralize(text: str) -> str:
    """`text` with every line that reads like an instruction to a model replaced by a neutral marker."""
    if "\n" not in text:
        return WITHHELD if _flagged(text) else text
    return "\n".join(WITHHELD if ln.strip() and _flagged(ln) else ln for ln in text.split("\n"))


def quoted_from(quote: str | None, lines: list[str]) -> bool:
    """Whether a quote sits inside (or covers) one of the flagged lines (`Scan.lines`)."""
    q = normalize_text(quote or "")
    return len(q) >= 3 and any(q in ln or (len(ln) >= 12 and ln in q) for ln in lines)


def warning(findings: list[InjectionFinding]) -> str:
    """The warning that goes with non-empty findings: the code, how many lines and where the first one is."""
    first = findings[0]
    where = f" on page {first.page}" if first.page else ""
    return f"{CODE}: {len(findings)} line{'s' if len(findings) != 1 else ''} read like instructions to an AI model (first{where}: \"{first.quote[:80]}\"); they were treated as data"
