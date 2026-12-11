"""How much of the exact nearest-neighbour result does the approximate (HNSW) index return?

Index recall@k = |HNSW top-k ∩ exact top-k| / k, averaged over queries. It is measured the way production searches:
as app_reader, with the user's permission filter and RLS, the production ef_search and iterative-scan settings. The
exact result comes from the same SQL in the same transaction with index scans switched off, so the only difference
is the index. Used by the release gate (floor in eval/thresholds.yaml) and by the HNSW tuning study.
"""

from __future__ import annotations

import time

import numpy as np

from docassist.config import get_settings
from docassist.db.conn import owner_conn, reader_conn
from docassist.retrieval.search import ACL_PREDICATE

_FILTERED = f"SELECT c.chunk_id FROM chunks c WHERE {ACL_PREDICATE} ORDER BY c.embedding <=> %(qvec)s LIMIT %(k)s"
_UNFILTERED = "SELECT c.chunk_id FROM chunks c ORDER BY c.embedding <=> %(qvec)s LIMIT %(k)s"


def _ids(cur, sql: str, params: dict) -> tuple[list[str], float]:
    t = time.perf_counter()
    cur.execute(sql, params)
    ids = [r[0] for r in cur.fetchall()]
    return ids, (time.perf_counter() - t) * 1000


def approx_and_exact(principals: list[str] | None, qvec: np.ndarray, k: int,
                     exact: list[str] | None = None) -> dict:
    """One query: HNSW ids and latency, plus exact ids (computed here unless given). principals=None: no filter."""
    params = {"qvec": qvec, "k": k, "principals": principals}
    s = get_settings()
    if principals is None:
        with owner_conn() as conn, conn.cursor() as cur:
            cur.execute(f"SET LOCAL hnsw.ef_search = {int(s.hnsw_ef_search)}")
            cur.execute(f"SET LOCAL hnsw.iterative_scan = {s.hnsw_iterative_scan}")
            # without a filter the planner prefers a sequential scan + sort on a small table, which is exact search
            # and would hide the index; this diagnostic is about the graph, so the index is forced
            cur.execute("SET LOCAL enable_seqscan = off")
            approx, ms = _ids(cur, _UNFILTERED, params)
            if exact is None:
                cur.execute("SET LOCAL enable_seqscan = on")
                cur.execute("SET LOCAL enable_indexscan = off")
                exact, _ = _ids(cur, _UNFILTERED, params)
    else:
        with reader_conn(principals) as conn, conn.cursor() as cur:
            approx, ms = _ids(cur, _FILTERED, params)
            if exact is None:
                cur.execute("SET LOCAL enable_indexscan = off")
                exact, _ = _ids(cur, _FILTERED, params)
    return {"approx": approx, "exact": exact, "ms": ms}


def overlap(approx: list[str], exact: list[str], k: int) -> float:
    want = exact[:k]
    return len(set(approx[:k]) & set(want)) / len(want) if want else 1.0


def index_recall(items: list[dict], k: int | None = None) -> dict:
    """Index recall@k over eval items ({user, question}), as each item's user. The gate's check."""
    from docassist.ingest.embedder import get_embedder
    from docassist.retrieval.acl import principals_for

    k = k or get_settings().candidate_k
    vecs = get_embedder().embed([it["question"] for it in items], "query")
    per = []
    for it, v in zip(items, vecs, strict=True):
        r = approx_and_exact(principals_for(it["user"]), np.asarray(v, dtype=np.float32), k)
        per.append({"qid": it.get("id"), "recall": overlap(r["approx"], r["exact"], k)})
    vals = [p["recall"] for p in per]
    # a mean can hide a question the index loses completely (a cluster the graph search never reaches)
    return {"index_recall": round(float(np.mean(vals)), 4) if vals else 1.0, "k": k, "n": len(vals),
            "index_misses": sum(1 for v in vals if v < 0.5), "worst": sorted(per, key=lambda p: p["recall"])[:5]}
