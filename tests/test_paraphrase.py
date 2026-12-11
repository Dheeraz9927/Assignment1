"""Questions without identifiers (docs/review/08 and docassist/data/paraphrase.py): every question must describe its
document without naming it, without containing the answer, without copying the page, and must fit one document."""

import json
from pathlib import Path

import pytest

from docassist.data.generate import Generator
from docassist.data.paraphrase import candidates, identifier_parts, leak_checks, paraphrase_items

ITEMS, STATS = paraphrase_items()
GEN = Generator(42)
GEN.make_identity()
GEN.make_all_docs()
IDS = identifier_parts(GEN)


def test_at_least_thirty_questions_over_five_kinds():
    assert len(ITEMS) >= 30
    assert len({it["paraphrase_kind"] for it in ITEMS}) == 5


def test_the_committed_file_is_what_the_generator_produces():
    path = Path(__file__).resolve().parent.parent / "eval" / "paraphrase.jsonl"
    assert [json.loads(line) for line in path.read_text().splitlines()] == ITEMS


@pytest.mark.parametrize("it", ITEMS, ids=[it["id"] for it in ITEMS])
def test_no_identifier_no_answer_and_nothing_copied(it):
    doc = next(d for d in GEN.docs if d.doc_id == it["expected_doc_ids"][0])
    item = {**it, "answer_values": [v for alts in it["must_include"] for v in alts]}
    assert leak_checks(item, doc.body, IDS) == []
    ident = doc.title.split()[-1] if doc.title.split()[-1][-1].isdigit() else doc.doc_id.rsplit("-", 1)[-1][:-3]
    assert ident.lower() not in it["question"].lower()


def test_every_description_fits_exactly_one_document():
    seen = {}
    for c in candidates(GEN):  # candidates() keeps only attribute combinations that occur once in the corpus
        seen.setdefault(c["question"], set()).add(c["doc"].doc_id)
    assert all(len(v) == 1 for v in seen.values())
    for it in ITEMS:
        assert seen[it["question"]] == set(it["expected_doc_ids"])


@pytest.mark.parametrize("bad,reason", [
    ("How long was incident INC-48213 out of action?", "identifier"),
    ("The API that takes card payments was down for 247 minutes in February 2025. Why?", "answer"),
    ("Incident report: the root cause was disk saturation on the primary database replica. How long?", "copies"),
])
def test_leak_checks_reject_bad_questions(bad, reason):
    doc = "Incident INC-48213 occurred on February 3, 2025. The root cause was disk saturation on the primary " \
          "database replica. Total downtime was 247 minutes."
    item = {"question": bad, "answer_values": ["247"], "must_include": [["247 min"]]}
    problems = leak_checks(item, doc, {"INC-48213", "48213"})
    assert any(p.startswith(reason) or reason in p for p in problems), problems
