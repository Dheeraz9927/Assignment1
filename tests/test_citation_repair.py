"""Citation repair when the model forgets [n]: by word overlap, or by the answer's numbers if exactly one source
contains them all. Ambiguous cases stay refusals."""

from docassist.answer.rag import _repair_citations
from docassist.retrieval.search import Hit


def hit(text: str, n: int = 0) -> Hit:
    return Hit(chunk_id=f"c{n}", doc_id=f"d{n}", ord=0, text=text, title="t", score=1.0)


RB1 = hit("Runbook RB-4417 describes operations for ledger-core. Pages are escalated to the engineering manager "
          "after 45 minutes without acknowledgement.", 1)
RB2 = hit("Runbook RB-6332 describes operations for pricing-engine. Pages are escalated to the engineering manager "
          "after 20 minutes without acknowledgement.", 2)
RB3 = hit("Runbook RB-2970 describes operations for search-indexer. Pages are escalated to the engineering manager "
          "after 45 minutes without acknowledgement.", 3)


def test_paraphrased_answer_is_cited_to_the_one_source_with_its_number():
    assert _repair_citations("Their manager gets called after 20 minutes.", [RB1, RB2, RB3]) == [2]


def test_number_found_in_two_sources_stays_unattributed():
    assert _repair_citations("Their manager gets called after 45 minutes.", [RB1, RB2, RB3]) == []


def test_answer_without_numbers_and_low_overlap_stays_unattributed():
    assert _repair_citations("Someone from the team is told eventually.", [RB1, RB2]) == []
