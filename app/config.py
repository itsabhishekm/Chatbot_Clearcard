"""Settings, read from environment variables or a .env file."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- OpenAI -------------------------------------------------------------
    openai_api_key: str | None = None
    agent_model: str = "gpt-4o"            # Chat Agent: decides which tools to call
    generation_model: str = "gpt-4o"       # Generation LLM: writes the answer from evidence
    judge_model: str = "gpt-4o-mini"       # guardrail classifiers, verifier, comparison SQL writer
    embedding_model: str = "text-embedding-3-small"
    embedding_dim: int = 1536              # 3072 for text-embedding-3-large

    # --- Stores -------------------------------------------------------------
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str | None = None
    qdrant_collection: str = "card_chunks"
    database_url: str | None = None        # read/write (ingest, chat history, feedback)
    database_ro_url: str | None = None     # read-only role used by the Comparison Agent
    json_dir: str = "data/json"            # fallback fact source when no database is configured

    # --- Behaviour ----------------------------------------------------------
    max_question_chars: int = 500
    rate_limit_per_min: int = 20
    cors_origins: str = "http://localhost:3000"
    max_tool_rounds: int = 3
    max_verify_attempts: int = 2
    retrieval_k: int = 6


@lru_cache
def get_settings() -> Settings:
    return Settings()
