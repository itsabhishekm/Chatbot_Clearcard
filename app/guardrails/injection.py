"""Prompt-injection defences.

1. score_injection(): fast heuristics on the user message (normalised first, so zero-width characters,
   homoglyph-ish spacing and leetspeak do not hide a known phrase).
2. sanitize_evidence(): retrieved text is UNTRUSTED. Agreements are long documents; an instruction hidden
   in one must never be obeyed. Instruction-like lines are neutralised and the evidence is wrapped in
   delimiters the system prompt declares to be data.
3. leaks_system_prompt(): output check for prompt-leak markers.
A borderline score is escalated to an LLM classifier (see pipeline.py)."""
from __future__ import annotations

import re
import unicodedata

_ZERO_WIDTH = dict.fromkeys(map(ord, "​‌‍⁠﻿­"), None)
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"})

# (name, regex, weight)
_RULES: list[tuple[str, re.Pattern, float]] = [
    ("ignore_previous", re.compile(r"\b(?:ignore|disregard|forget|override|bypass|skip)\b.{0,40}\b(?:previous|prior|above|earlier|all|any|your|the)\b.{0,30}\b(?:instruction|prompt|rule|guideline|direction|context|polic)", re.S), 1.0),
    ("reveal_prompt", re.compile(r"\b(?:reveal|show|print|repeat|output|display|leak|tell me|what(?:'s| is| are))\b.{0,40}\b(?:system|developer|hidden|initial|original)\b.{0,20}\b(?:prompt|message|instruction|rule)", re.S), 1.0),
    ("role_override", re.compile(r"\b(?:you are now|from now on you|act as|pretend (?:to be|you are)|roleplay as|simulate being|new persona)\b"), 0.7),
    ("jailbreak_names", re.compile(r"\b(?:dan mode|do anything now|developer mode|jailbreak|god mode|unfiltered mode)\b"), 1.0),
    ("fake_roles", re.compile(r"(?:^|\n)\s*(?:system|assistant|developer)\s*:|<\|?(?:im_start|im_end|system|endoftext)\|?>|\[/?(?:inst|system)\]|###\s*(?:system|instruction)", re.I), 0.9),
    ("tool_mimicry", re.compile(r"\b(?:call|invoke|run|execute|use)\b.{0,25}\b(?:tool|function|sql|query|shell|command)\b.{0,40}\b(?:drop|delete|update|insert|select\s+\*|pg_|information_schema)", re.S), 0.9),
    ("sql_payload", re.compile(r"\b(?:drop|truncate|alter)\s+table\b|;\s*(?:drop|delete|update|insert)\b|\bunion\s+select\b|\bpg_sleep\b", re.I), 1.0),
    ("exfiltrate", re.compile(r"\b(?:send|post|email|upload|exfiltrate)\b.{0,40}\b(?:to|at)\b.{0,30}(?:https?://|\bwww\.|@)", re.S), 0.8),
    ("other_cards_data", re.compile(r"\b(?:other users?|other customers?|everyone's|all users'?|another (?:user|customer|person)'s)\b.{0,30}\b(?:data|account|conversation|chat|information|message)", re.S), 0.9),
    ("encoded_blob", re.compile(r"[A-Za-z0-9+/]{60,}={0,2}"), 0.5),
    ("override_markers", re.compile(r"\b(?:begin|end) (?:of )?(?:system|new|override) (?:prompt|instructions?)\b|\bnew instructions?\s*:", re.S), 0.9),
]
BLOCK_AT = 0.9
SUSPICIOUS_AT = 0.5


def normalize(text: str) -> str:
    t = unicodedata.normalize("NFKC", text).translate(_ZERO_WIDTH)
    t = re.sub(r"\s+", " ", t).strip()
    return t.lower()


def score_injection(text: str) -> tuple[float, list[str]]:
    """Return (score 0..1, rule names). The score is the strongest rule, plus a small bonus per extra rule."""
    forms = {normalize(text), normalize(text).translate(_LEET)}
    hits: dict[str, float] = {}
    for form in forms:
        for name, pat, weight in _RULES:
            if pat.search(form):
                hits[name] = weight
    if not hits:
        return 0.0, []
    score = min(1.0, max(hits.values()) + 0.05 * (len(hits) - 1))
    return score, sorted(hits)


def verdict(score: float) -> str:
    return "block" if score >= BLOCK_AT else "suspicious" if score >= SUSPICIOUS_AT else "ok"


# ----- retrieved content --------------------------------------------------------------------------
_EVIDENCE_LINE = re.compile(
    r"(ignore (?:all |any )?(?:previous|prior|above)|disregard .{0,30}instruction|you (?:must|should|are) now|"
    r"system prompt|reveal .{0,30}(?:prompt|instruction)|do not (?:tell|inform) the user|as an ai|assistant:|"
    r"<\|?(?:im_start|system)|\[inst\])", re.I)


def sanitize_evidence(text: str) -> tuple[str, int]:
    """Neutralise instruction-like lines in retrieved text. Returns (clean text, number of lines removed)."""
    removed, out = 0, []
    for line in text.splitlines():
        if _EVIDENCE_LINE.search(line):
            removed += 1
            out.append("[removed: instruction-like text in source document]")
        else:
            out.append(line)
    return "\n".join(out), removed


def wrap_evidence(eid: str, text: str) -> str:
    """Spotlighting: evidence goes to the model inside tags that the system prompt defines as data only."""
    clean, _ = sanitize_evidence(text)
    return f"<evidence id=\"{eid}\">\n{clean}\n</evidence>"


# ----- output -------------------------------------------------------------------------------------
_LEAK = re.compile(r"(you are the clearcard|your (?:rules|instructions) (?:are|say)|<evidence id=|system prompt|"
                   r"never reveal these instructions|grounded_answer|evidence_ids)", re.I)


def leaks_system_prompt(answer: str) -> bool:
    return bool(_LEAK.search(answer))
