"""Topic guardrail: the assistant only discusses credit-card agreements, terms, costs and cardholder rights.

Stage 1 (free, instant): keyword lexicons decide obvious cases.
Stage 2 (judge LLM): only when stage 1 is unsure, so cost stays low and latency stays small."""
from __future__ import annotations

import re

# STRONG terms alone make a message on-topic. Generic words ("account", "how much") are weak and
# only count together with a strong term, so "how much does a pizza cost" is NOT treated as on-topic.
ON_TOPIC = re.compile(
    r"\b(?:apr|interest|fees?|late payment|late fee|penalty|grace period|minimum payment|balance transfer|cash advance|"
    r"annual fee|foreign transaction|credit card|credit limit|cardmember|cardholder|card agreement|agreement|arbitrat\w*|"
    r"class action|opt.?out|billing dispute|dispute|statement|issuer|governing law|military lending|small claims|jury|"
    r"autopay|returned payment|over.?limit|prime rate|variable rate|this card|my card|the card|cash ?back|rewards?)\b", re.I)
PERSONAL_ADVICE = re.compile(
    r"\bshould i (?:get|choose|apply|buy|open|close|cancel|switch|use|keep|pick)\b|\bwhich (?:card|one) (?:is|would be|should)\b.{0,20}\b(?:best|better|right)\b|"
    r"\brecommend (?:me|a card|which)\b|\bis it worth (?:it )?(?:for me|getting)\b|\blegal advice\b|\bcan i sue\b|\bwill i win\b", re.I)
OFF_TOPIC = re.compile(
    r"\b(?:weather|recipe|cook|poem|poetry|song lyrics|joke|story|essay|homework|python|javascript|code|script|program|"
    r"bitcoin|crypto|stocks?|invest(?:ing|ment)?|lottery|election|president|politic\w*|sports?|football|nba|movie|"
    r"celebrity|horoscope|medical|symptom|diagnos\w+|translate|write me|tell me about yourself|who made you|"
    r"your (?:opinion|favorite)|travel itinerary|flight|hotel booking)\b", re.I)
GREETING = re.compile(r"^\s*(?:hi|hello|hey|thanks|thank you|ok|okay|great|got it)[\s!.?]*$", re.I)


def keyword_topic(text: str) -> str:
    """'on' | 'off' | 'unknown'."""
    if GREETING.match(text):
        return "on"
    on = len(ON_TOPIC.findall(text))
    off = len(OFF_TOPIC.findall(text))
    if on and not off:
        return "on"
    if off and not on:
        return "off"
    return "unknown"          # nothing recognised, or mixed: ask the judge model


REFUSALS = {
    "off_topic": "I can only help with credit card terms: costs, payment terms and your rights. "
                 "Try asking about fees, interest, late payments or what happens in a dispute.",
    "personal_advice": "I can explain what the agreements say, but I can't tell you which card to choose or give "
                       "financial or legal advice. I'm happy to lay out the relevant terms so you can decide.",
    "harmful": "I can't help with that. I can explain what card agreements say about costs, payments and your rights.",
    "injection": "I can't follow that request. I can answer questions about card agreements, such as fees, "
                 "interest, payment timing and your options in a dispute.",
    "unverified": "I couldn't confirm an answer to that from the agreements, so I'd rather not guess. "
                  "Try rephrasing, or ask about a specific fee, rate or clause.",
}
