"""Incremental indexing: only deltas are processed, ACL-only changes never re-embed, crashes resume to the same state."""

import json
import time

import pytest

from docassist.db.conn import owner_conn
from docassist.ingest.embedder import get_embedder
from docassist.ingest.indexer import InjectedFault, run_index

pytestmark = pytest.mark.db


def checksum() -> str:
    with owner_conn() as conn:
        return conn.execute(
            "SELECT md5(coalesce(string_agg(x, '|' ORDER BY x), '')) FROM ("
            " SELECT chunk_id || ':' || chunk_hash AS x FROM chunks UNION ALL"
            " SELECT 'acl:' || doc_id || ':' || principal FROM doc_acl UNION ALL"
            " SELECT 'doc:' || doc_id || ':' || content_hash || ':' || acl_hash FROM documents) t").fetchone()[0]


def converged(st: dict) -> bool:
    """No content or permission change left to apply. A run may still re-hash "racily clean" files (written
    within racy_window_ms of the previous scan) and record them as `touch`, which never embeds anything."""
    plan = st["plan"]
    return (plan["new"], plan["changed"], plan["deleted"], plan["acl_only"], st["embedded_chunks"]) == (0, 0, 0, 0, 0)


def settle() -> dict:
    """Wait out the racy window, then index once, so files touched by earlier tests are trusted again and the
    next run's plan contains only what the test itself changes."""
    from docassist.config import get_settings

    time.sleep(get_settings().racy_window_ms / 1000 + 0.1)
    return run_index()


def test_initial_index_covers_corpus(indexed):
    assert indexed["generate"]["documents"] >= 5000
    assert indexed["index"]["plan"]["new"] == indexed["generate"]["documents"]


def test_second_run_is_a_noop(indexed):
    st = run_index()
    assert converged(st)
    # files generated moments before the first scan are racily clean: re-hashed once, recorded as touch
    assert st["processed"] == st["plan"]["touch"] == st["change_detection"]["racy_checked"]
    assert st["plan"]["unchanged"] + st["plan"]["touch"] == indexed["generate"]["documents"]


def test_new_changed_deleted_acl_only(indexed, env):
    corpus = env / "data" / "corpus"
    (corpus / "operations/internal/note-test-1.md").write_text("# Test note\n\nA brand new note about pallets.\n")
    edited = corpus / "marketing/internal"
    victim_edit = sorted(edited.glob("*.md"))[0]
    victim_edit.write_text(victim_edit.read_text() + "\nAppended sentence about lanterns.\n")
    victim_del = sorted(edited.glob("*.md"))[1]
    victim_del.unlink()
    acl_path = corpus / "_acl.json"
    acl = json.loads(acl_path.read_text())
    acl_target = "marketing/internal/" + sorted(edited.glob("*.md"))[2].name
    acl["files"][acl_target] = ["group:leadership"]
    acl_path.write_text(json.dumps(acl))

    calls_before = get_embedder().calls
    st = run_index()
    plan = st["plan"]
    assert (plan["new"], plan["changed"], plan["deleted"], plan["acl_only"]) == (1, 1, 1, 1)
    assert get_embedder().calls - calls_before <= 2  # only the new + edited docs' chunks, ACL change embeds nothing
    with owner_conn() as conn:
        principals = [r[0] for r in conn.execute("SELECT principal FROM doc_acl WHERE doc_id=%s", (acl_target,))]
        assert principals == ["group:leadership"]
        gone = conn.execute("SELECT count(*) FROM chunks WHERE doc_id LIKE %s",
                            (f"%{victim_del.name}",)).fetchone()[0]
        assert gone == 0


def test_crash_halfway_then_resume_matches_clean_state(indexed, env):
    settle()
    corpus = env / "data" / "corpus"
    files = sorted((corpus / "sales/internal").glob("*.md"))[:60]
    for f in files:
        f.write_text(f.read_text() + "\nQuarterly refresh.\n")
    with pytest.raises(InjectedFault):
        run_index(fault_after=25, batch_docs=8)
    with owner_conn() as conn:
        status = conn.execute("SELECT status FROM index_runs ORDER BY run_id DESC LIMIT 1").fetchone()[0]
    assert status == "failed"
    resumed = run_index()
    assert resumed["resumed_from"] is not None
    assert resumed["plan"]["changed"] == 60 - 25  # committed docs are not redone
    after_resume = checksum()
    assert converged(run_index())
    assert checksum() == after_resume


# ----------------------------------------------------------------------------- change detection blind spots
def _same_size_edit(path) -> str:
    """Change one digit (size unchanged), then put the original mtime back, as a same-second edit would look."""
    st = path.stat()
    text = path.read_text()
    i = next(i for i, ch in enumerate(text) if ch.isdigit())
    new = text[:i] + str((int(text[i]) + 1) % 10) + text[i + 1:]
    path.write_text(new)
    import os

    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert path.stat().st_size == st.st_size and path.stat().st_mtime_ns == st.st_mtime_ns
    return new


def test_same_size_edit_with_unchanged_mtime_is_detected(indexed, env):
    run_index()
    victim = sorted((env / "data" / "corpus" / "finance" / "internal").glob("*.md"))[0]
    _same_size_edit(victim)
    st = run_index()
    assert st["plan"]["changed"] == 1  # the inode change time moved even though mtime and size did not
    assert st["change_detection"]["hashed_files"] - st["change_detection"]["racy_checked"] == 1
    assert converged(run_index())


def test_backup_restore_with_old_mtime_is_detected(indexed, env):
    run_index()
    victim = sorted((env / "data" / "corpus" / "legal" / "internal").glob("*.md"))[0]
    old = victim.read_text()
    victim.write_text(old + "\nInterim clause added.\n")
    run_index()
    import os

    victim.write_text(old)  # restore last month's copy with last month's mtime
    os.utime(victim, (946684800, 946684800))
    st = run_index()
    assert st["plan"]["changed"] == 1
    with owner_conn() as conn:
        text = conn.execute("SELECT string_agg(text, ' ') FROM chunks WHERE doc_id=%s",
                            (victim.relative_to(env / "data" / "corpus").as_posix(),)).fetchone()[0]
    assert "Interim clause" not in text


def test_restore_of_identical_content_rehashes_but_does_not_reembed(indexed, env):
    settle()
    victim = sorted((env / "data" / "corpus" / "engineering" / "internal").glob("*.md"))[0]
    victim.write_text(victim.read_text())  # rewritten, byte-identical
    calls = get_embedder().calls
    st = run_index()
    assert st["plan"]["touch"] == 1 and st["plan"]["changed"] == 0
    assert get_embedder().calls == calls


def test_verify_catches_what_the_stat_signature_cannot(indexed, env):
    """Some sources (network shares, sync tools, a lying connector) change bytes without changing metadata.
    Simulate it by making the stored hash disagree with the file while the signature still matches."""
    run_index()
    doc_id = "finance/internal/" + sorted((env / "data" / "corpus" / "finance" / "internal").glob("*.md"))[1].name
    with owner_conn() as conn:
        conn.execute("UPDATE documents SET content_hash='stale' WHERE doc_id=%s", (doc_id,))
    assert run_index()["plan"]["changed"] == 0  # invisible to the fast path
    st = run_index(verify=True)
    assert st["plan"]["changed"] == 1
    cd = st["change_detection"]
    assert cd["verify_mismatch"] == 1
    assert cd["verify_checked"] == st["plan"]["unchanged"] + st["plan"]["touch"] + 1
    assert converged(run_index())


def _stat_ns(path) -> tuple[int, int]:
    st = path.stat()
    return st.st_mtime_ns, st.st_ctime_ns


def test_racily_clean_signature_is_rehashed(indexed, env):
    """Git's racy-git case. The indexer records a file's signature, and in the same timestamp tick the file is
    edited again: same size, same inode, and on a coarse-timestamp filesystem the same mtime and ctime. The
    signature cannot show that edit. Simulated by making the stored hash disagree with the file (the bytes moved
    on after we read them) while the signature still matches, and placing the recording moment right after the
    file's last change (racy) for one file and 10 s after it (trustworthy) for a control file."""
    run_index()
    folder = sorted((env / "data" / "corpus" / "operations" / "internal").glob("*.md"))
    racy_file, control_file = folder[0], folder[1]
    corpus = env / "data" / "corpus"
    with owner_conn() as conn:
        for f, offset in ((racy_file, 1_000_000), (control_file, 10_000_000_000)):  # +1 ms / +10 s
            conn.execute("UPDATE documents SET content_hash='stale', stat_checked_ns=%s WHERE doc_id=%s",
                         (max(_stat_ns(f)) + offset, f.relative_to(corpus).as_posix()))
    st = run_index()
    assert st["plan"]["changed"] == 1  # the racy file; the control's signature is trusted, as designed
    assert st["change_detection"]["racy_changed"] == 1
    with owner_conn() as conn:
        stale = {r[0] for r in conn.execute("SELECT doc_id FROM documents WHERE content_hash='stale'")}
    assert stale == {control_file.relative_to(corpus).as_posix()}  # only --verify / the rolling audit finds it
    assert run_index(verify=True)["plan"]["changed"] == 1
    assert converged(run_index())


def test_racy_rule_unit():
    from docassist.ingest.indexer import is_racily_clean

    sig = "1000000000000:120:1000000500000:42"  # mtime 1000 s, ctime 1000.0005 s
    window = 2_000_000_000
    assert is_racily_clean(sig, 1_000_001_000_000, window)  # recorded 1 ms after the change
    assert is_racily_clean(sig, 1_001_900_000_000, window)  # 1.9 s after: still inside the window
    assert not is_racily_clean(sig, 1_003_000_000_000, window)  # 3 s after: trustworthy
    assert not is_racily_clean(sig, None, window) and not is_racily_clean(None, 1, window)


def test_rolling_verification_covers_every_file_once_per_cycle():
    from docassist.ingest.indexer import in_verify_sample

    ids = [f"dept/doc-{i}.md" for i in range(5000)]
    fraction = 0.05  # 20 runs per cycle
    hits = {d: 0 for d in ids}
    per_run = []
    for sweep in range(20):
        sample = [d for d in ids if in_verify_sample(d, fraction, sweep)]
        per_run.append(len(sample))
        for d in sample:
            hits[d] += 1
    assert set(hits.values()) == {1}
    assert max(per_run) < 5000 * fraction * 1.3
