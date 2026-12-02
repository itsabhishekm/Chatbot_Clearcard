"""PII detection and redaction (regex + validators; no network, no model).

Applied to every user message BEFORE it reaches OpenAI, Qdrant, Postgres or LangSmith, and to every answer
before it is shown. A cardholder never needs to type their own SSN or card number for this assistant, so
detected values are replaced with placeholders and the user is told."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# order matters: more specific patterns first, so a card number is not mistaken for a phone number
_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("ssn", re.compile(r"(?<!\d)(?!000|666|9\d\d)\d{3}[- ]?(?!00)\d{2}[- ]?(?!0000)\d{4}(?!\d)")),
    ("security_code", re.compile(r"\b(?:cvv2?|cvc2?|cid|security code)\s*(?:is|:|#)?\s*\d{3,4}\b", re.I)),
    ("account_number", re.compile(r"\b(?:account|acct|routing|member)\s*(?:number|no\.?|num|#)?\s*(?:is|:|#)?\s*\d{6,17}\b", re.I)),
    ("dob", re.compile(r"\b(?:dob|d\.o\.b\.|date of birth|born(?: on)?)\s*(?:is|:)?\s*"
                       r"(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|[A-Za-z]{3,9}\.? \d{1,2},? \d{4}|\d{4}-\d{2}-\d{2})", re.I)),
    ("password", re.compile(r"\b(?:password|passcode|pin)\s*(?:is|:)\s*\S+", re.I)),
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")),
    ("phone", re.compile(r"(?<![\d.])(?:\+?1[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?!\d)")),
    ("street_address", re.compile(r"\b\d{1,5}\s+(?:[A-Z][a-zA-Z]+\s){1,3}(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|Court|Ct|Way|Place|Pl)\b\.?")),
]
_CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


def luhn_ok(digits: str) -> bool:
    d = [int(c) for c in digits if c.isdigit()]
    if not 13 <= len(d) <= 19:
        return False
    total = 0
    for i, n in enumerate(reversed(d)):
        if i % 2:
            n *= 2
            n -= 9 if n > 9 else 0
        total += n
    return total % 10 == 0


@dataclass
class Finding:
    kind: str
    start: int
    end: int


@dataclass
class RedactionResult:
    text: str
    findings: list[Finding] = field(default_factory=list)

    @property
    def kinds(self) -> list[str]:
        return sorted({f.kind for f in self.findings})


def find_pii(text: str) -> list[Finding]:
    found: list[Finding] = []
    taken: list[tuple[int, int]] = []

    def free(s: int, e: int) -> bool:
        return all(e <= a or s >= b for a, b in taken)

    for m in _CARD_RE.finditer(text):                       # payment card numbers (Luhn-checked) first
        if luhn_ok(m.group()) and free(m.start(), m.end()):
            found.append(Finding("card_number", m.start(), m.end())); taken.append((m.start(), m.end()))
    for kind, pat in _PATTERNS:
        for m in pat.finditer(text):
            if free(m.start(), m.end()):
                found.append(Finding(kind, m.start(), m.end())); taken.append((m.start(), m.end()))
    return sorted(found, key=lambda f: f.start)


def redact(text: str) -> RedactionResult:
    findings = find_pii(text)
    out, pos = [], 0
    for f in findings:
        out.append(text[pos:f.start]); out.append(f"[{f.kind.upper()}]"); pos = f.end
    out.append(text[pos:])
    return RedactionResult("".join(out), findings)


def redact_unless_allowed(text: str, allowed_text: str) -> RedactionResult:
    """Output-side redaction. Issuer phone numbers or addresses that appear in the retrieved evidence are
    public contact details and may be repeated; anything else that looks like PII is removed."""
    findings = [f for f in find_pii(text) if text[f.start:f.end] not in allowed_text]
    out, pos = [], 0
    for f in findings:
        out.append(text[pos:f.start]); out.append(f"[{f.kind.upper()}]"); pos = f.end
    out.append(text[pos:])
    return RedactionResult("".join(out), findings)
