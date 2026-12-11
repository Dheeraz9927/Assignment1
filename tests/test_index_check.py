"""Standing check on the approximate vector index (docs/review/08-hnsw-tuning.md): index recall against exact search,
measured as each question's user with the permission filter, and the count of questions the index loses."""

import pytest

from docassist.config import get_settings
from docassist.evaluation.runner import load_questions
from docassist.retrieval.index_check import index_recall, overlap


def test_overlap_counts_the_exact_top_k_found():
    assert overlap(["a", "b", "c"], ["a", "c", "d"], 3) == pytest.approx(2 / 3)
    assert overlap(["x"], [], 5) == 1.0  # nothing visible: nothing to miss


@pytest.mark.db
def test_shipped_index_returns_the_exact_result_for_the_gate_questions(indexed):
    r = index_recall(load_questions())
    assert r["n"] == 74 and r["k"] == get_settings().candidate_k
    assert r["index_recall"] >= 0.98 and r["index_misses"] == 0


@pytest.mark.db
def test_check_catches_an_index_that_stops_scanning_after_the_permission_filter(indexed):
    s = get_settings()
    s.hnsw_ef_search, s.hnsw_iterative_scan = 40, "off"  # what a latency "optimisation" might do
    try:
        r = index_recall(load_questions())
    finally:
        s.hnsw_ef_search, s.hnsw_iterative_scan = 400, "relaxed_order"
    assert r["index_recall"] < 0.98 and r["index_misses"] > 0
