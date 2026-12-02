"""Plain-language explanations of credit-card terms, for questions that are not about one card
("what is a grace period?"). Curated by hand, deliberately free of any issuer-specific figures; statutory
figures are limited to ones that have been stable (60-day billing-error notice, 36% MLA cap, 21-day statement lead time).
The assistant cites these as "General explanation", never as a card's agreement."""
from __future__ import annotations

import re

from app.schemas import Evidence

GENERAL_NOTE = "General explanation of the term, not taken from any one card's agreement."

ENTRIES: list[tuple[str, str, str]] = [
    ("APR (annual percentage rate)", r"\bapr\b|interest rate|annual percentage",
     "APR is the yearly cost of borrowing on a card, shown as a percentage. Interest is charged on balances you carry past the due date. "
     "A card can have different APRs for purchases, balance transfers and cash advances."),
    ("Variable rate and the Prime Rate", r"variable|prime rate|prime \+|margin",
     "A variable APR moves with a benchmark, most often the Prime Rate. Many agreements state it as Prime plus a margin, "
     "so the margin stays fixed while the total rate changes when Prime changes. The margin you get often depends on your creditworthiness."),
    ("Grace period (how to avoid interest)", r"grace|avoid (paying )?interest|interest.free|pay (in )?full",
     "The interest grace period usually means you pay no interest on new purchases if you pay the full statement balance by the due date each month. "
     "It generally does not apply to cash advances, and a balance carried from the previous month can remove it. "
     "It is different from any extra time to pay before a late fee. Federal rules require statements to be sent at least 21 days before the due date."),
    ("Late payment fee", r"late (payment )?fee|pay(ing)? late|miss(ed)? (a )?payment",
     "A late payment fee is charged when the minimum payment is not received by the due date. Many agreements charge a lower first-time amount "
     "and a higher amount if you are late again within a set number of billing periods, and the fee usually cannot exceed the minimum payment due."),
    ("Penalty APR", r"penalty",
     "A penalty APR is a higher rate that may apply if you pay late by a set number of days. Some cards state no penalty APR."),
    ("Balance transfer", r"balance transfer|transfer (a )?balance",
     "A balance transfer moves debt from another account onto the card. It usually has a fee (a percentage of the amount, sometimes with a minimum dollar amount) "
     "and its own APR, which can differ from the purchase APR."),
    ("Cash advance", r"cash advance|atm",
     "A cash advance is borrowing cash against the card, for example at an ATM. It usually has a fee and a higher APR, and interest usually starts right away with no grace period."),
    ("Annual fee", r"annual fee|yearly fee|membership fee",
     "An annual fee is a yearly charge for holding the card. Many cards have none; premium and rewards cards often charge one."),
    ("Foreign transaction fee", r"foreign|international|abroad|overseas",
     "A foreign transaction fee is a percentage added to purchases made in another currency or processed outside the United States."),
    ("Minimum payment", r"minimum payment|minimum due",
     "The minimum payment is the smallest amount you must pay by the due date to avoid a late fee. Paying only the minimum means interest keeps building on the remaining balance."),
    ("Arbitration clause", r"arbitrat",
     "An arbitration clause says certain disputes with the issuer are decided by a private arbitrator rather than in court. Many agreements let you reject it by written notice within a set time after opening the account. "
     "Small-claims court is often still allowed."),
    ("Class action waiver", r"class.action|group lawsuit",
     "A class action waiver says you agree to bring claims on your own, not as part of a group lawsuit."),
    ("Jury trial waiver", r"\bjury\b",
     "A jury trial waiver says that if a dispute does go to court, a judge decides it rather than a jury."),
    ("Right to reject (opt out of) arbitration", r"opt.?out|reject",
     "Some agreements let you opt out of arbitration by sending written notice by a deadline, often shortly after you open the account. The agreement states the deadline and how to send notice."),
    ("Billing errors (Fair Credit Billing Act)", r"billing (error|dispute)|fcba|dispute a charge|chargeback",
     "Under the Fair Credit Billing Act you can dispute a billing error by writing to the issuer within 60 days after the statement that shows it was sent."),
    ("Military Lending Act (MLA)", r"military|\bmla\b|servicemember|scra",
     "The Military Lending Act limits the cost of credit to covered service members and their dependents to a 36% military annual percentage rate, and restricts mandatory arbitration for them."),
    ("Governing law", r"governing law|which state|state law",
     "The governing law clause says which state's law, together with federal law, applies to the agreement. It is often the state where the issuer is based."),
    ("Credit limit and over-limit", r"credit limit|over.?limit",
     "The credit limit is the most you can charge. Issuers may only charge an over-the-limit fee if you have agreed to allow transactions over the limit."),
]


def lookup(term: str, limit: int = 2) -> list[Evidence]:
    t = (term or "").lower()
    hits = [(name, text) for name, pat, text in ENTRIES if re.search(pat, t, re.I)]
    if not hits:
        hits = [(n, x) for n, _, x in ENTRIES if any(w for w in re.findall(r"[a-z]{4,}", t) if w in n.lower())]
    return [Evidence(id="", kind="glossary", field_name=None, quote=None, page=None,
                     text=f"{name}: {text} ({GENERAL_NOTE})") for name, text in hits[:limit]]
