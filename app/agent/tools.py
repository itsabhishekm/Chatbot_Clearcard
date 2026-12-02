"""The four tools. The card is fixed at construction time (ToolBox is built per request from the validated
card_key); tool arguments cannot name a card, so a prompt cannot redirect retrieval to another card."""
from __future__ import annotations

from app.config import Settings
from app.ingest.chunks import FIELD_LABELS
from app.retrieval import fee_calc, glossary
from app.retrieval.compare import SqlRejected, run_comparison
from app.retrieval.qdrant_store import payload_to_evidence, search_card
from app.schemas import ALL_CARDS_KEY, CardInfo, Evidence, FactRow

ALLOWED_ARGS = {
    "clause_search": {"query"}, "card_facts": {"fields"}, "compare_cards": {"question"}, "glossary": {"term"},
    "fee_calculator": {"kind", "balance", "months", "repeat_late", "minimum_payment_due", "apr", "prime_rate"},
}


def fact_evidence(card: CardInfo, f: FactRow) -> Evidence:
    label = FIELD_LABELS.get(f.field_name, f.field_name)
    if f.status == "found":
        val = f.display or f.raw_value or "found"
    elif f.status == "stated_none":
        val = "None (the agreement states there is none)"
    elif f.status == "not_applicable":
        val = "Not applicable to this card"
    else:
        val = "Not stated in the submitted agreement"
    text = f"Card: {card.card_name}. {label}: {val}."
    if f.quote:
        text += f" Agreement wording (page {f.page}): \"{f.quote}\""
    return Evidence(id="", kind="field", text=text, card_key=card.card_key, card_name=card.card_name, field_name=f.field_name,
                    quote=f.quote or None, page=f.page, source_pdf=f.source_pdf)


class ToolBox:
    def __init__(self, card: CardInfo, settings: Settings, qdrant, embedder, facts, llms, sql_executor=None):
        self.card, self.s, self.qdrant, self.embedder, self.facts, self.llms, self.sql = card, settings, qdrant, embedder, facts, llms, sql_executor

    @property
    def market(self) -> bool:
        return self.card.card_key == ALL_CARDS_KEY

    def run(self, name: str, args: dict) -> list[Evidence]:
        if name not in ALLOWED_ARGS:
            return []
        args = {k: v for k, v in (args or {}).items() if k in ALLOWED_ARGS[name]}      # drops any 'card_key' the model invents
        try:
            return getattr(self, f"_{name}")(**args)
        except (TypeError, ValueError, SqlRejected) as e:
            return [Evidence(id="", kind="calc", text=f"Tool {name} could not run: {e}")] if name != "compare_cards" else []

    def _clause_search(self, query: str) -> list[Evidence]:
        key = None if self.market else self.card.card_key
        k = self.s.retrieval_k * 2 if self.market else self.s.retrieval_k
        hits = search_card(self.qdrant, self.s.qdrant_collection, self.embedder, str(query)[:300], key, k=k)
        return [payload_to_evidence("", sc, p) for sc, p in hits]

    def _card_facts(self, fields: list[str]) -> list[Evidence]:
        wanted = [f for f in fields if f in FIELD_LABELS][:8]
        if not wanted:
            return []
        if self.market:                                   # one table per field, every card on one row
            return [self._table(f) for f in wanted[:4]]
        return [fact_evidence(self.card, f) for f in self.facts.get_facts(self.card.card_key, wanted)]

    def _table(self, field: str) -> Evidence:
        lines = []
        for c in self.facts.list_cards():
            f = next(iter(self.facts.get_facts(c.card_key, [field])), None)
            if f is None:
                continue
            if f.status == "found":
                val = f"{f.display}" + (f" (page {f.page})" if f.page else "")
            elif f.status == "stated_none":
                val = "None (the agreement states there is none)"
            else:
                val = "Not stated in the submitted agreement"
            lines.append(f"- {c.card_name} ({c.issuer}): {val}")
        label = FIELD_LABELS.get(field, field)
        return Evidence(id="", kind="table", field_name=field,
                        text=f"{label}, for each card in the dataset (latest submitted agreements):\n" + "\n".join(lines))

    def _glossary(self, term: str) -> list[Evidence]:
        return glossary.lookup(str(term)[:200])

    def _fee_calculator(self, kind: str, balance: float | None = None, months: int | None = None, repeat_late: bool = False,
                        minimum_payment_due: float | None = None, apr: float | None = None, prime_rate: float | None = None):
        if self.market:
            raise ValueError("choose a specific card to calculate a fee or interest for it")
        if kind == "late_fee":
            fact = next(iter(self.facts.get_facts(self.card.card_key, ["late_fee"])), None)
            if not fact or fact.status != "found":
                raise ValueError("the agreement does not state a late fee")
            fee, note = fee_calc.late_fee(fact, repeat_late, minimum_payment_due)
            return [Evidence(id="", kind="calc", card_key=self.card.card_key, card_name=self.card.card_name, field_name="late_fee",
                             page=fact.page, source_pdf=fact.source_pdf, quote=fact.quote or None,
                             text=f"Calculated for {self.card.card_name}: {note}. Source terms: {fact.display}")]
        if kind == "interest":
            if balance is None or months is None:
                raise ValueError("balance and months are required")
            fact = next(iter(self.facts.get_facts(self.card.card_key, ["purchase_apr"])), None)
            if not fact or fact.status != "found":
                raise ValueError("the agreement does not state a purchase APR")
            lines = []
            for label, rate in fee_calc.resolve_apr(fact, prime_rate, apr):
                amt = fee_calc.interest_estimate(balance, rate, months)
                lines.append(f"At the {label} APR of {rate:g}%, carrying ${balance:g} for {months} months with no payments or new "
                             f"purchases costs about ${amt:,.2f} in interest.")
            return [Evidence(id="", kind="calc", card_key=self.card.card_key, card_name=self.card.card_name, field_name="purchase_apr",
                             page=fact.page, source_pdf=fact.source_pdf, quote=fact.quote or None,
                             text="Estimate (monthly compounding; issuers use daily balances). " + " ".join(lines)
                                  + f" Source terms: {fact.display}")]
        raise ValueError("unknown calculation")

    def _compare_cards(self, question: str) -> list[Evidence]:
        if self.sql is None:
            return []
        sql, table, _ = run_comparison(str(question)[:300], self.llms.write_sql, self.sql)
        return [Evidence(id="", kind="sql", text=f"Comparison across cards in the dataset (query: {sql}):\n{table}")]
