import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import pytest

from app.config import Settings
from app.ingest.index_qdrant import index_directory
from app.llm import ToolCall
from app.retrieval.compare import SqliteExecutor
from app.retrieval.embeddings import HashEmbedder
from app.retrieval.facts import JsonFactsRepo
from app.retrieval.qdrant_store import make_client
from app.schemas import (GroundedAnswer, GroundedSentence, InjectionVerdict, SentenceVerdict, SqlDraft, TopicVerdict, VerifierReport)

DATA = str(pathlib.Path(__file__).resolve().parents[1] / "data" / "json")
CITI = "citibank_n_a__citi_double_cash"


class FakeLLMs:
    """Scriptable stand-in for OpenAI. `answers` is a queue of GroundedAnswer returned by generate()."""
    def __init__(self):
        self.calls = {"generate": 0, "plan": 0, "topic": 0, "injection": 0, "verify": 0}
        self.plans: list[list[ToolCall]] = []
        self.answers: list[GroundedAnswer] = []
        self.topic_label = "on_topic"
        self.is_injection = False
        self.unsupported: set[int] = set()
        self.sql = "SELECT card_name, annual_fee_usd FROM cc.v_card_compare ORDER BY annual_fee_usd DESC LIMIT 5"
        self.seen_evidence = []

    def classify_topic(self, text):
        self.calls["topic"] += 1
        return TopicVerdict(label=self.topic_label)

    def classify_injection(self, text):
        self.calls["injection"] += 1
        return InjectionVerdict(is_injection=self.is_injection)

    def plan(self, question, history, card_name, have, round_no):
        self.calls["plan"] += 1
        return self.plans.pop(0) if self.plans else []

    def generate(self, question, history, evidence, pii_notice, feedback):
        self.calls["generate"] += 1
        self.seen_evidence = evidence
        return self.answers.pop(0) if self.answers else GroundedAnswer(sentences=[
            GroundedSentence(text="Hello.", type="meta")])

    def verify(self, answer, evidence):
        self.calls["verify"] += 1
        return VerifierReport(verdicts=[SentenceVerdict(index=i, supported=i not in self.unsupported) for i in range(len(answer.sentences))])

    def write_sql(self, question):
        return self.sql


def S(text, ids=(), type="claim"):
    return GroundedSentence(text=text, type=type, evidence_ids=list(ids))


@pytest.fixture(scope="session")
def settings():
    return Settings(qdrant_url=":memory:", json_dir=DATA, openai_api_key=None, qdrant_collection="t")


@pytest.fixture(scope="session")
def embedder():
    return HashEmbedder()


@pytest.fixture(scope="session")
def qdrant(embedder):
    c = make_client(":memory:")
    index_directory(DATA, c, "t", embedder)
    return c


@pytest.fixture(scope="session")
def facts():
    return JsonFactsRepo(DATA)


@pytest.fixture
def llms():
    return FakeLLMs()


@pytest.fixture
def graph(settings, qdrant, embedder, facts, llms):
    from app.agent.graph import build_graph
    from app.agent.tools import ToolBox
    from app.schemas import ALL_CARDS, ALL_CARDS_KEY
    cards = {c.card_key: c for c in facts.list_cards()}
    get_card = lambda k: ALL_CARDS if k == ALL_CARDS_KEY else cards.get(k)
    ex = SqliteExecutor(facts.flat_rows())
    return build_graph(settings, llms, get_card, lambda c: ToolBox(c, settings, qdrant, embedder, facts, llms, ex))


def ask(graph, q, card=CITI, history=None):
    out = graph.invoke({"card_key": card, "question": q, "history": history or []})
    return out["final"], out
