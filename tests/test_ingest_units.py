import re

from docassist.ingest.acl import acl_hash, effective_acl
from docassist.ingest.chunker import chunk_text

ACL = {"rules": [{"prefix": "hr/", "principals": ["group:dept-hr"]},
                 {"prefix": "hr/confidential/", "principals": ["group:dept-hr-confidential"]}],
       "files": {"hr/confidential/x.md": ["group:dept-hr-confidential", "user:carol"]}}


def test_acl_inheritance_and_override():
    assert effective_acl("hr/policy.md", ACL) == ["group:dept-hr"]
    assert effective_acl("hr/confidential/y.md", ACL) == ["group:dept-hr-confidential"]  # nearest folder wins
    assert effective_acl("hr/confidential/x.md", ACL) == ["group:dept-hr-confidential", "user:carol"]
    assert effective_acl("finance/x.md", ACL) == []  # deny by default


def test_acl_hash_order_independent():
    assert acl_hash(["b", "a"]) == acl_hash(["a", "b"])


def test_chunker_windows_and_title():
    text = "# Title\n\n" + " ".join(f"w{i}" for i in range(300))
    chunks = chunk_text(text, "Title", size=120, overlap=20)
    assert len(chunks) == 3
    assert all(c.text.startswith("Title\n") for c in chunks)
    assert "w100" in chunks[0].text and "w100" in chunks[1].text  # overlap
    assert chunk_text(text, "Title", 120, 20)[0].chunk_hash == chunks[0].chunk_hash  # deterministic


def test_sentence_chunker_keeps_sentences_whole_and_overlaps_by_whole_sentences():
    sents = [f"Sentence {i} has exactly seven words here." for i in range(40)]  # 7 words each
    text = "# Title\n\n" + " ".join(sents[:20]) + "\n\n" + " ".join(sents[20:])
    chunks = chunk_text(text, "Title", size=50, overlap=15, mode="sentences")
    bodies = [c.text.split("\n", 1)[1] for c in chunks]
    for b in bodies:
        assert b.startswith("Sentence") and b.rstrip().endswith("here.")  # never cut mid-sentence
        assert len(b.split()) <= 50
    for a, b in zip(bodies, bodies[1:], strict=False):  # the next chunk starts with the previous one's last 2 sentences
        tail = " ".join(a.split()[-14:])
        assert b.replace("\n", " ").startswith(tail)
    covered = {int(w) for b in bodies for w in re.findall(r"Sentence (\d+)", b)}
    assert covered == set(range(40))


def test_sentence_chunker_without_overlap_and_with_an_overlong_sentence():
    long = " ".join(["word"] * 130) + "."
    chunks = chunk_text(f"# T\n\nShort one. {long} Another short one.", "T", size=50, overlap=0, mode="sentences")
    sizes = [len(c.text.split("\n", 1)[1].split()) for c in chunks]
    assert max(sizes) <= 50 and sum(sizes) == 2 + 130 + 3  # no overlap: every word appears exactly once
