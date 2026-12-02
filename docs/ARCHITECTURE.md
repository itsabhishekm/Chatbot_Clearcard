# Card assistant (Clearcard chatbot backend)

Answers a cardholder's questions about **one** credit-card agreement, from the extract-v2 JSON your pipeline produced.
OpenAI models, LangChain + LangGraph, Qdrant for vectors, Postgres for facts and chat history, guardrails on both sides.

```
Chat panel (Next.js) -> FastAPI (SSE, rate limit)
   -> input guardrails (PII redact, injection, topic)
   -> LangGraph agent -> tools: clause_search (Qdrant) | card_facts (Postgres) | fee_calculator | compare_cards (read-only SQL)
   -> generator (answers from evidence only, structured: one sentence + evidence ids each)
   -> verifier (ids, numbers, LLM entailment; retry, then drop unsupported sentences)
   -> output guardrail (PII, prompt-leak) -> streamed answer + citations
```

## Front end
`web/index.html` is the Clearcard "Understand my card" page wired to this API (card picker from `GET /cards`, key terms with source quotes from `GET /cards/{key}/summary`, streaming chat, citations, thumbs feedback). The API serves it at `http://127.0.0.1:8000/`, so there is no CORS setup. Tested in headless Chrome (desktop, mobile width, dark mode) against a scripted-LLM server.

## Run it
```bash
cp .env.example .env                       # add OPENAI_API_KEY (and LANGSMITH_API_KEY if you want traces)
docker compose up -d postgres qdrant       # builds cc schema + seeds (from ../_pipeline_work/db) and the chat schema
pip install -r requirements.txt
python -m app.ingest.load_postgres data/json          # JSON -> Postgres cc.*   (re-runnable)
python -m app.ingest.index_qdrant data/json --recreate --register    # JSON -> vectors in Qdrant, registered in chat.vector_chunks
#   add  --pdf-root "C:/Users/ADMIN/Downloads/2026_Q1"  to also index full agreement text (page chunks)
uvicorn app.api.main:get_app --factory --port 8000
pytest                                                # 54 offline tests (+3 Postgres tests with TEST_DATABASE_URL)
python -m app.evals.run_evals --mode guardrails       # release gate (see Evals)
```
Without `DATABASE_URL` the API reads facts from `data/json` and keeps chat history in memory, so you can try it with only Qdrant + OpenAI.

## Data models
**Postgres** (one database, two schemas)
- `cc.*` is your existing pipeline schema, unchanged: issuers, cards, card_versions, documents, field_values (value, quote, page, sha256), regulation_mentions, ...  `db/05_extend_enums.sql` only adds the `RULE` approach tag the JSON uses.
- `chat.sessions, messages, message_citations, feedback, guardrail_events, vector_chunks, eval_runs, eval_results` (`db/10_chat_schema.sql`). Messages hold the **PII-redacted** text only; guardrail events store the rule that fired, never the raw text. `vector_chunks` links each Qdrant point to its `cc` row for audit and re-indexing.
- `cc.v_card_compare`: one flat row per card (latest validated terms). The only thing the comparison tool can read, through the `chat_ro` role (SELECT on 4 views, read-only transactions, 3 s timeout).

**Qdrant** collection `card_chunks` (1536-d cosine, `text-embedding-3-small`). Point id = uuid5(card|version|type|key), so re-indexing overwrites.
Chunk types: `field` (value + exact quote + page), `regulation`, `summary`, and optional `page` (full clause text). "Not stated" fields get a chunk too, so the bot says so instead of guessing.
Payload: `card_key, card_name, bank_name, issuer, chunk_type, field_name, status, page, source_pdf, source_sha256, quote, text, version_date, is_latest, ...` with keyword indexes on card_key, chunk_type, field_name, status, reg_code and a bool index on is_latest.

## Two modes
- **All cards (default, general questions):** no `card_key`. `card_facts` returns one table per field with every card on a row ("what is the late fee?" gives the picture across cards), `clause_search` spans all cards, `compare_cards` handles rankings and averages, and `glossary` gives plain-language definitions of terms (hand-written in `app/retrieval/glossary.py`, cited as "General explanation", never as an agreement). `fee_calculator` asks the user to choose a card.
- **One card:** `card_key` set. Everything is limited to that card, as described below.
The page's dropdown switches modes; switching starts a new conversation.

## Retrieval and answering
1. `card_key` comes from the request and is checked against the known cards. Tools are built per request with that key; **tool arguments cannot name a card** (an invented `card_key` argument is dropped), so retrieval stays on the card the user opened.
2. The agent (gpt-4o) picks tools, up to 3 rounds; if it picks none, a default clause search runs.
3. Evidence is numbered E1.. and wrapped as data; instruction-like lines in retrieved text are neutralised.
4. The generator returns structured sentences `{text, type: claim|not_stated|meta, evidence_ids}`.
5. Verifier: every claim needs valid evidence ids; every number must appear in the cited evidence; then a gpt-4o-mini entailment check. Failures trigger up to 2 regenerations, then unsupported sentences are dropped, and if nothing survives the user gets a safe "couldn't confirm" reply.
6. Arithmetic (late fee, interest estimate) is done by `fee_calculator`, never by the model.

## Guardrails
| Stage | What | How |
|---|---|---|
| Input | PII (SSN, Luhn-checked card numbers, email, phone, DOB, account/routing numbers, CVV, passwords, street address) | regex + validators; redacted **before** OpenAI, Qdrant, Postgres, LangSmith |
| Input | Prompt injection | normalised heuristics (zero-width, leetspeak), score; grey zone goes to a gpt-4o-mini classifier; earlier user turns are scanned too |
| Input | Topic | strong-keyword allow/deny lists, then LLM judge for unclear messages; refuses off-topic, personal/financial/legal advice, harmful requests; 500-char cap |
| Retrieval | Indirect injection | evidence sanitised and delimited; system prompt declares it data |
| Tools | SQL | sqlglot AST check (one SELECT, whitelisted views, no dangerous functions, LIMIT forced) **and** a read-only DB role |
| Output | Grounding, PII, prompt leak | verifier above; PII not present in the evidence is redacted; leak markers replaced by a refusal |
| API | Abuse | per-client rate limit, request size limits, CORS allow-list, no internal errors to the client |

## API (SSE)
`POST /chat {card_key, question, session_id?, history?[<=6]}` streams events:
`status {node}` ... `refusal {key}` (if refused) `token {text}` ... `citations [{marker, field_name, page, quote, source_pdf, kind}]` `done {message_id, session_id, trace_id, status}` or `error {message}`.
Tokens are streamed after verification (an unverified sentence is never shown, so the text is not streamed live from the model).
`POST /feedback {message_id, rating: 1|-1, comment?}` stores the vote and, when LangSmith is configured, attaches it to the trace (`trace_id` = LangGraph run id). `GET /cards`, `GET /health`.

```ts
const res = await fetch("/chat", {method: "POST", headers: {"content-type": "application/json"},
  body: JSON.stringify({card_key, question})});
const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();   // split on "\n\n", parse "event:" / "data:" lines
```

## Evals and release gate
`app/evals/golden.jsonl` (116 rows, built from the JSON by `build_golden.py`: 100 answerable questions with reference answers + 15 attack/off-topic/advice cases + 1 PII case).
`run_evals.py --mode retrieval|guardrails|full`; `full` runs the real agent and scores RAGAS faithfulness and context recall (`pip install -r requirements-eval.txt`). Gates: retrieval recall >= 0.90, faithfulness >= 0.90, context recall >= 0.80, refusal accuracy = 1.0, false refusals <= 5%. Exit code 1 blocks the deploy.

## What has and has not been run
Run here: all 54 offline tests (guardrails, chunking, Qdrant in-memory search, SQL validator, fee maths, the full LangGraph flow with scripted fake LLMs including retry/drop/refuse paths, the SSE API), plus the 3 integration tests against a real **PostgreSQL 16** (both schemas created, 10 cards loaded twice to prove idempotency, `PgFactsRepo` equals the JSON, read-only role blocked from writes and base tables, chat store round trip). The guardrail eval passes 16/16 with 0 false refusals.
**Not run:** anything that calls OpenAI (agent quality, real embeddings, RAGAS scores), the Qdrant server (only its in-process mode), Docker, LangSmith. Retrieval recall quoted by the offline hash embedder is not a measure of semantic search. Run `--mode full` once you have a key and treat its numbers as the real baseline.

## Known limits
- Data quality comes from the JSON: Citi, Synchrony and Chase versions are dated by PDF creation date, and card names for three cards are PDF file titles. Amex/Wells list APR as Prime + margin, so interest estimates need `prime_rate` (the assistant will say so rather than invent one).
- 10 cards are loaded; the same code scales to the 454-PDF run once those JSONs exist.
- The in-memory rate limiter is per process; use a gateway or Redis behind several workers.
