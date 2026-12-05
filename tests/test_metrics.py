"""The metric code itself is tested on hand-computed cases - a gate is only as good as its arithmetic."""

import math
import statistics

from docassist.evaluation.metrics import (
    aggregate,
    fact_hits,
    gate,
    groundedness,
    interval,
    mrr,
    ndcg_at,
    paired,
    recall_at,
    score_item,
    sign_test,
    wilson,
)
from docassist.evaluation.runner import confirm_failure


def test_ranking_metrics():
    ranked = ["a", "b", "c", "d"]
    assert recall_at(ranked, ["c", "z"], 3) == 0.5
    assert mrr(ranked, ["c"]) == 1 / 3
    assert mrr(ranked, ["z"]) == 0
    assert math.isclose(ndcg_at(ranked, ["a"], 5), 1.0)
    assert math.isclose(ndcg_at(ranked, ["b"], 5), 1 / math.log2(3))


def test_fact_matching_is_format_tolerant():
    assert fact_hits("The budget is $4.2 million [1].", [["4.2 million", "4.2m"]]) == [True]
    assert fact_hits("Salary: $128,000", [["128000"]]) == [True]
    assert fact_hits("It caused 47 minutes of downtime", [["47 min"]]) == [True]
    assert fact_hits("It caused 74 minutes", [["47 min"]]) == [False]


def test_groundedness():
    assert groundedness("The budget is 4.2 million [1].", ["Project X has a budget of $4.2 million."]) == 1.0
    assert groundedness("Revenue doubled in Mars colonies [1].", ["Project X has a budget of $4.2 million."]) == 0.0


def _ans(answer, refused, retrieved, cited):
    return {"answer": answer, "refused": refused, "debug": {"total_ms": 10},
            "retrieved": [{"doc_id": d} for d in retrieved],
            "citations": [{"doc_id": d, "snippet": "budget of $4.2 million"} for d in cited]}


def test_score_item_detects_leak_and_refusal():
    item = {"id": "q1", "type": "permission_denied", "user": "bob", "question": "?", "expected_answer": "",
            "forbidden_doc_ids": ["secret.md"], "must_not_include": [["4.2 million"]]}
    leaked = score_item(item, _ans("It is $4.2 million", False, ["secret.md"], ["secret.md"]), lambda d: d != "secret.md")
    assert leaked["leak"] and not leaked["passed"]
    ok = score_item(item, _ans("I can't find this", True, ["public.md"], []), lambda d: True)
    assert not ok["leak"] and ok["passed"]


def test_gate_floor_ceiling_and_regression():
    th = {"floors": {"recall_at_5": 0.9}, "ceilings": {"leakage_count": 0}, "max_drop_vs_baseline": 0.05,
          "regression_metrics": ["answer_correctness"]}
    good = gate({"recall_at_5": 0.95, "leakage_count": 0, "answer_correctness": 0.9}, th, {"answer_correctness": 0.92})
    assert good["passed"]
    regressed = gate({"recall_at_5": 0.95, "leakage_count": 0, "answer_correctness": 0.8}, th, {"answer_correctness": 0.92})
    assert not regressed["passed"] and regressed["failed"] == ["answer_correctness (regression)"]
    leak = gate({"recall_at_5": 0.95, "leakage_count": 1, "answer_correctness": 0.92}, th, None)
    assert not leak["passed"]


def test_aggregate_counts():
    item = {"id": "q1", "type": "factual", "user": "u", "question": "?", "expected_answer": "",
            "expected_doc_ids": ["a.md"], "must_include": [["4.2 million"]]}
    r = score_item(item, _ans("budget of $4.2 million [1]", False, ["a.md", "b.md"], ["a.md"]), lambda d: True)
    m = aggregate([r])
    assert m["recall_at_5"] == 1.0 and m["answer_correctness"] == 1.0 and m["citation_precision"] == 1.0


def test_groundedness_uses_the_full_cited_chunk_not_the_preview():
    """Regression: groundedness used to be scored against the 400-character UI preview, so a fact that sits later
    in a long chunk counted as unsupported."""
    item = {"id": "q1", "type": "factual", "user": "u", "question": "?", "expected_answer": "",
            "expected_doc_ids": ["a.md"], "must_include": [["4.2 million"]]}
    text = "Background. " + "The steering group reviews open actions weekly. " * 20 + "The approved budget is 4.2 million."
    ans = _ans("The approved budget is 4.2 million [1].", False, ["a.md"], ["a.md"])
    ans["citations"][0].update(snippet=text[:400], text=text)
    assert "4.2" not in text[:400]
    assert score_item(item, ans, lambda d: True)["groundedness"] == 1.0


# ----------------------------------------------------------------------------- error bars and paired comparison
def test_wilson_interval_hand_checked():
    lo, hi = wilson(48, 48)  # 48/48 correct: the honest claim is "at least ~93%", not "exactly 100%"
    assert 0.925 < lo < 0.927 and hi == 1.0
    lo, hi = wilson(39, 48)  # 81%, the no-hybrid run
    assert 0.67 < lo < 0.69 and 0.89 < hi < 0.91
    assert wilson(0, 0) == (0.0, 1.0)


def test_interval_uses_wilson_for_yes_no_and_standard_error_for_graded():
    assert interval([1.0] * 48)["low"] == wilson(48, 48)[0]
    graded = interval([1.0, 0.5, 0.5, 1.0, 0.333, 1.0])
    se = statistics.stdev([1.0, 0.5, 0.5, 1.0, 0.333, 1.0]) / math.sqrt(6)
    assert math.isclose(graded["high"] - graded["low"], 2 * 1.96 * se, abs_tol=1e-3)
    assert interval([None, None]) is None


def test_paired_comparison_sees_what_the_averages_hide():
    base = {f"q{i}": i >= 3 for i in range(10)}  # q0-q2 failed in the baseline
    now = [{"qid": f"q{i}", "passed": i < 3 or i >= 6} for i in range(10)]  # q0-q2 fixed, q3-q5 broken
    assert sum(base.values()) == sum(r["passed"] for r in now)  # same pass count, same averages
    pr = paired(now, base)
    assert pr["newly_failing"] == ["q3", "q4", "q5"] and pr["newly_passing"] == ["q0", "q1", "q2"]
    verdict = gate({}, {"max_newly_failing": 2}, {"questions": base}, now)
    assert not verdict["passed"] and verdict["failed"] == ["newly_failing_questions (paired)"]
    assert gate({}, {"max_newly_failing": 2}, {"questions": base}, [{"qid": "q3", "passed": False}])["passed"]


def test_sign_test():
    assert sign_test(0, 0) == 1.0
    assert sign_test(3, 0) == 0.125  # 3 regressions, 0 fixes: (1/2)^3
    assert sign_test(9, 0) <= 0.002 # the no-hybrid change: 9 newly failing, none fixed
    assert sign_test(3, 3) > 0.5


# ----------------------------------------------------------------------------- re-check on fail
def _r(passed: bool, leak: bool = False) -> dict:
    return {"passed": passed, "leak": leak, "fail_reasons": [] if passed else ["answer missing expected fact(s)"]}


def _asker(outcomes):
    it = iter(outcomes)
    return lambda: next(it)


def test_recheck_clears_a_one_off_failure_only_if_every_reask_passes(env):
    cleared = confirm_failure(_r(False), _asker([_r(True), _r(True)]), 2)
    assert cleared["passed"] and cleared["recheck"]["cleared"]
    assert cleared["recheck"]["first_fail_reasons"] == ["answer missing expected fact(s)"]
    kept = confirm_failure(_r(False), _asker([_r(True), _r(False)]), 2)
    assert not kept["passed"] and kept["recheck"]["retries_passed"] == [True, False]


def test_recheck_never_reasks_passes_or_leaks_and_keeps_a_leak_from_a_reask(env):
    def never():
        raise AssertionError("must not re-ask")

    assert confirm_failure(_r(True), never, 2) == _r(True)
    assert confirm_failure(_r(False, leak=True), never, 2)["leak"]
    worse = confirm_failure(_r(False), _asker([_r(True), _r(False, leak=True)]), 2)
    assert worse["leak"] and not worse["passed"]


# ----------------------------------------------------------------------------- latency percentiles
def test_p95_interval_contains_the_estimate_and_narrows_with_more_samples():
    import random

    from docassist.evaluation.studies import describe, pct, pct_interval

    rng = random.Random(3)
    small = [rng.lognormvariate(6.4, 0.25) for _ in range(50)]
    large = [rng.lognormvariate(6.4, 0.25) for _ in range(1000)]
    lo_s, hi_s = pct_interval(small, 95)
    lo_l, hi_l = pct_interval(large, 95)
    assert lo_s <= pct(small, 95) <= hi_s and lo_l <= pct(large, 95) <= hi_l
    assert hi_l - lo_l < hi_s - lo_s  # 1,000 questions pin p95 down far better than 50
    assert describe(large)["p95_ci95"] == [lo_l, hi_l]
    assert pct([5.0], 95) == 5.0 and pct_interval([5.0], 95) == [5.0, 5.0]
