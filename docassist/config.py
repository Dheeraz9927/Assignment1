from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """All runtime configuration. Override with DOCASSIST_* environment variables."""

    model_config = SettingsConfigDict(env_prefix="DOCASSIST_", env_file=".env", extra="ignore")

    # Owner connection (schema + indexer). Local dev defaults only - synthetic data.
    database_url: str = "postgresql://docassist:docassist@localhost:5432/docassist"
    # Where eval runs are recorded. Experiments index into their own database but report here.
    results_database_url: str | None = None
    # Query-time roles: retrieval runs as app_reader (RLS forced), agent SQL as agent_ro (SELECT only).
    reader_user: str = "app_reader"
    reader_password: str = "app_reader_dev"
    agent_user: str = "agent_ro"
    agent_password: str = "agent_ro_dev"
    # Plans the agent's SQL for the cost check (EXPLAIN only, never executes). Bypasses RLS so the planner sees
    # real table sizes: RLS predicates depend on a per-request setting and get a 0.5% default selectivity.
    planner_user: str = "agent_planner"
    planner_password: str = "agent_planner_dev"

    data_dir: Path = ROOT / "data"
    cache_dir: Path = ROOT / ".cache"
    eval_dir: Path = ROOT / "eval"

    # Models (Ollama)
    ollama_url: str = "http://localhost:11434"
    embed_model: str = "nomic-embed-text"
    embed_dim: int = 768
    gen_model: str = "qwen2.5:1.5b"
    agent_model: str = "qwen2.5:3b"
    # "ollama" uses the LLM; "extractive" is a deterministic no-LLM answerer (fast, CI fallback);
    # "fake" embeddings are hash based and only meant for unit tests.
    answerer: str = "ollama"
    embedder: str = "ollama"
    llm_timeout_s: float = 300.0
    gen_temperature: float = 0.0  # 0 = greedy decoding; >0 only for noise experiments
    # Caches make repeated runs of an unchanged config instant. Turn them off to measure real latency and
    # run-to-run variance (DOCASSIST_LLM_CACHE=false DOCASSIST_QUERY_CACHE=false).
    llm_cache: bool = True
    # Cost accounting: every model call for a request is logged to llm_usage, tagged with the serving release
    usage_log: bool = True
    release: str = "dev"
    query_cache: bool = True  # query embeddings; document embeddings are always cached by content hash

    # Connection pools for the query-time roles (one pool per role, shared by all requests)
    pool_min: int = 1
    pool_max: int = 10

    # Indexer change detection: share of unchanged-looking files whose content is re-hashed on every run
    # (a rolling audit that catches edits the stat signature cannot see). 0 disables; --verify forces 1.0.
    verify_fraction: float = 0.0
    # Git's "racily clean" rule: a signature recorded within this many ms of the file's own mtime/ctime is not
    # trusted on the next run (a same-tick edit could hide behind it). 2 s covers 1 s (HFS+, ext3) and 2 s (FAT)
    # timestamp resolution plus small clock skew on network mounts.
    racy_window_ms: int = 2000

    # Retrieval / chunking (the eval gate guards these)
    chunk_size: int = 120  # words
    chunk_overlap: int = 25  # words
    chunker: str = "words"  # words (fixed word windows) | sentences (whole sentences packed up to chunk_size)
    top_k: int = 5
    candidate_k: int = 40
    hybrid: bool = True
    # withhold retrieved passages that read like instructions to the assistant (docassist/safety.py)
    injection_screen: bool = True
    # wrap retrieved text in <document> tags and tell the model it is data, not instructions (spotlighting)
    spotlight: bool = True
    # strip images, links and HTML from every reply. Off only to show the gate failing without it
    output_filter: bool = True
    # Measurement only: exact nearest-neighbour search instead of the approximate HNSW index, so a retrieval
    # comparison measures chunking and embeddings rather than the luck of an index build. Slow at scale.
    exact_search: bool = False
    hnsw_ef_search: int = 400  # HNSW candidate list per query (tuning: docs/review/08-hnsw-tuning.md)
    hnsw_iterative_scan: str = "relaxed_order"  # pgvector 0.8: keep scanning when the ACL filter removes rows
    rrf_k: int = 60

    # Agent
    agent_max_steps: int = 6
    sql_row_limit: int = 200
    sql_timeout_ms: int = 3000
    sql_max_cost: float = 50_000  # planner cost units; 0 = off. Calibration: docs/review/07-query-cost-guard.md

    @property
    def corpus_dir(self) -> Path:
        return self.data_dir / "corpus"

    @property
    def audit_jsonl(self) -> Path:
        return self.data_dir / "audit" / "tool_calls.jsonl"

    def role_url(self, user: str, password: str) -> str:
        from urllib.parse import urlsplit, urlunsplit

        parts = urlsplit(self.database_url)
        host = parts.hostname or "localhost"
        port = f":{parts.port}" if parts.port else ""
        return urlunsplit((parts.scheme, f"{user}:{password}@{host}{port}", parts.path, "", ""))

    @property
    def reader_url(self) -> str:
        return self.role_url(self.reader_user, self.reader_password)

    @property
    def agent_url(self) -> str:
        return self.role_url(self.agent_user, self.agent_password)

    @property
    def planner_url(self) -> str:
        return self.role_url(self.planner_user, self.planner_password)


@lru_cache
def get_settings() -> Settings:
    return Settings()
