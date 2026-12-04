# 1. Change detection: when mtime and size lie

> The indexer skips a file when mtime and size have not changed. A file can be edited with the same size within
> the same second, or restored from a backup with an old mtime. How would you detect that, and what does a full
> content hash cost at 3 million files and 4 TB for one run?

## Short answer

- The stat check is only a fast path for deciding **what to hash**. Whether a document is re-embedded is
  always decided by a SHA-256 of its content. The risk in the question is the fast path *skipping* a file that did
  change, so I made the fast path harder to fool and added an audit that does not trust it at all.
- **Signature:** the fast path now compares `mtime_ns:size:ctime_ns:inode`, not `mtime:size`.
  - `ctime` is the inode change time. User tools cannot set it: `touch`, `cp -p`, `rsync -t`, `tar x` and backup
    restores all bump it to "now", even when they put back an old mtime.
  - The inode catches atomic "write a temp file, then rename" saves.
  - Both of your scenarios are reproduced in tests and are detected.
  - This is the same signature that restic uses, and close to borg's default (ctime, size, inode). Both chose it
    for the reason you raise: programs can reset mtime, but not ctime.
- **The same-second case, handled the way Git handles it ("racily clean").** If the indexer records a file's
  signature in the same timestamp tick as the file's last change, a further edit in that tick could leave every
  field unchanged. So a signature recorded within 2 seconds of the file's own mtime or ctime is not trusted: the
  next run re-hashes that file. Only files edited in the last moments before a run pay this, and they pay one hash,
  never an embedding.
- **Rolling verification:** every run also re-hashes a slice of the files whose signature did *not* change
  (`verify_fraction`), so every file is checked once per cycle whatever its metadata says. `docassist index
  --verify` re-hashes everything.
- **Cost of a full content hash at 4 TB:** the hashing itself is about **25 core-minutes**. Reading the bytes is
  the real cost:
  - on GCS, a same-region full read costs about **$1–2 per run** (mostly GET operations) plus roughly an hour of
    worker time;
  - on SharePoint, a full download is limited by Graph throttling, not money.

  In production we would compare the hashes and version stamps that SharePoint and GCS already return in their
  listings and delta feeds. They change whenever the content changes, so a full verification costs one listing
  pass rather than a 4 TB download.

## What changed in the code

| Piece | Where |
|---|---|
| Stat signature `mtime_ns:size:ctime_ns:inode`, stored per document | [sources.py](../../docassist/ingest/sources.py), `documents.stat_sig` in [schema.sql](../../docassist/db/schema.sql) |
| Content is hashed when the signature changed, **or** the stored signature is racily clean, **or** the file is in this run's audit sample; the hash decides | `plan_changes` in [indexer.py](../../docassist/ingest/indexer.py) |
| Racily-clean rule: when each signature was recorded is stored (`stat_checked_ns`), and a signature recorded within `racy_window_ms` (default 2,000) of the file's mtime/ctime is re-checked on the next run | `is_racily_clean` in [indexer.py](../../docassist/ingest/indexer.py), [config.py](../../docassist/config.py) |
| Rolling audit: each run re-hashes a different `verify_fraction` of files, covering all of them once per `1/fraction` runs | `in_verify_sample` in [indexer.py](../../docassist/ingest/indexer.py) |
| Full audit on demand | `docassist index --verify` |
| Per-run counters: files and bytes hashed, racy re-checks and the changes they found, audit checks, audit mismatches | `change_detection` in each run's stats |

The decision for each file:

```
signature unchanged, not racy, not sampled  ->  skip (no read)
otherwise read + SHA-256:
    hash differs                             ->  changed  (re-chunk, re-embed only the chunks whose text changed)
    hash same, ACL differs                   ->  acl_only (no embedding)
    hash same, signature differs or racy     ->  touch    (store the signature and when it was recorded, no embedding)
```

## Evidence

Tests in [tests/test_indexer.py](../../tests/test_indexer.py):

| Test | Scenario | Result |
|---|---|---|
| `test_same_size_edit_with_unchanged_mtime_is_detected` | One digit changed, so the size is identical, then the original mtime is restored to the nanosecond with `os.utime` | Detected as `changed`. The old `mtime + size` check would have skipped it. |
| `test_backup_restore_with_old_mtime_is_detected` | An edit is indexed, then last month's copy is restored with an mtime from the year 2000 | Detected as `changed`, and the edited text is gone from the index |
| `test_restore_of_identical_content_rehashes_but_does_not_reembed` | File rewritten byte for byte | `touch`, with 0 embedding calls |
| `test_racily_clean_signature_is_rehashed` | The file changes again after the indexer read it, with the signature unchanged (a same-tick edit). One file's signature was recorded 1 ms after its last change, a control file's 10 s after | The first is re-hashed and detected (`racy_changed = 1`). The control is correctly trusted, and only `--verify` finds it |
| `test_racy_rule_unit` | Signatures recorded 1 ms, 1.9 s and 3 s after the change | Racy, racy, trusted |
| `test_verify_catches_what_the_stat_signature_cannot` | Bytes differ but the metadata is unchanged (a network share, sync tool or faulty connector) | Missed by the fast path, caught by `--verify` (`verify_mismatch = 1`) |
| `test_rolling_verification_covers_every_file_once_per_cycle` | 5,000 ids, `verify_fraction = 0.05` | Every file is verified exactly once in 20 runs, about 5% per run |

There was also a real-world example while preparing these answers. Regenerating the corpus rewrote all 5,540
files, so every inode and ctime changed. The next run re-hashed 5,515 files and marked 5,428 as `touch`, with
**0 chunks re-embedded**. When the signature is wrong, the cost is a hash, never an embedding.

**Where the signature is still blind:**
- the system clock is rolled back during an edit;
- raw block-level edits;
- filesystems that do not keep ctime or inode numbers faithfully, for example some SMB/NFS mounts and FUSE drivers.
  restic has an `--ignore-inode` option for exactly this; per source, I would do the same and rely more on the
  audit there.

The rolling audit exists for exactly these cases, and every audit mismatch is counted, so a non-zero rate is an
alert to look at that source.

## Cost of one full content hash: 3M files, 4 TB

Measured on this machine (Apple M4 Pro, Python `hashlib`, one core, data already in memory):

| Algorithm | Throughput |
|---|---|
| SHA-256 (hardware-accelerated) | **2.66 GB/s** |
| BLAKE2b | 1.38 GB/s |
| MD5 | 0.82 GB/s |

The whole prototype corpus (5,540 files, 2.9 MB) re-hashes in **0.33 s** with `--verify`.

At 4 TB:

| Cost component | Estimate | Notes |
|---|---|---|
| CPU for SHA-256 | 4 TB ÷ 2.66 GB/s ≈ **1,500 core-seconds ≈ 25 core-minutes** | Negligible: under $1 of compute |
| Per-file overhead | 3M opens and requests | Matters more than bytes for small files: at 1–5 ms per object request, 3M objects is 1–4 worker-hours, run in parallel |
| **GCS, own re-hash** (same region) | 3M GET requests × ~$0.0004 per 1,000 ≈ **$1.20**, same-region egress $0 | About 1 hour with ~10 workers at ~100 MB/s each, so a few dollars of VM time. Total **≈ $2–5 per full run.** |
| **GCS, provider hash** | 3M objects ÷ 1,000 per list page = 3,000 list calls ≈ **$0.02** | Listings return `generation`, which changes on *every* overwrite, including a restore of an old version. `generation` is the primary signal: the hashes are not always present (`md5Hash` is missing on composite objects, and `crc32c` on objects encrypted with customer-managed keys) |
| **SharePoint, own re-hash** | 4 TB through Microsoft Graph | No egress fee. The limit is Graph throttling, applied per tenant and per app: a full download is bounded by the throttled rate rather than by money, and it competes with the delta feed for the same quota. Not something to do routinely. |
| **SharePoint, provider hash** | Paginated listing or delta | `driveItem` carries `cTag`, which changes with the content only (`eTag` also changes on metadata edits), and `file.hashes.quickXorHash`, so verification is a listing, not a download. The delta feed can omit `cTag` in some cases, so the connector falls back to the hash, or a re-hash, when it is missing |

**What I would run in production:**
1. **Initial load:** the content hash comes free, because we read every byte anyway to extract text.
2. **Steady state:** SharePoint delta queries and GCS Pub/Sub notifications drive changes. The signature is the
   provider's version stamp: `generation` on GCS, `cTag`/`quickXorHash` on SharePoint. mtime is not used.
3. **Weekly full verification** against the provider hashes: one listing pass, a few cents.
4. **Rolling own re-hash** of 1–2% of files per day (40–80 GB a day). This catches extraction bugs and connector
   faults that the provider stamps cannot. On GCS it costs about $0.05 a day.
5. **Alert on `verify_mismatch > 0`.** A mismatch means a change feed missed something, so the source's delta
   cursor should be re-baselined.

## How this compares with established tools

I checked the approach against tools that have solved the same problem for years:

| Tool | What it compares before trusting a file as unchanged | Notes |
|---|---|---|
| **Git** | mtime, ctime, inode, size, mode, uid/gid | Plus the "racily clean" rule for edits in the same timestamp tick, which I adopted. Git does not trust nanosecond fields or inode by default, because some filesystems report them unreliably |
| **restic** (backup) | mtime, ctime, size, inode | Requires both mtime and ctime to match because programs can reset mtime. Same signature as mine |
| **borg** (backup) | ctime, size, inode (default) | "The ctime always gets updated … the app cannot reset it" |
| **rsync** (default quick check) | size, mtime | The weak case from your question: an edit with a preserved mtime is missed unless `--checksum` is used |

One trade-off is shared by all of them: anything that rewrites files wholesale (an rsync migration, a restore,
regenerating the corpus) changes every ctime and triggers one full re-read. Here that costs a re-hash and no
re-embedding: 5,515 files re-hashed and 0 chunks embedded in the example above.

**Sources:**
- [Git: racy git](https://git-scm.com/docs/racy-git)
- [restic: change detection](https://restic.readthedocs.io/en/latest/040_backup.html) and
  [restic issue 2179](https://github.com/restic/restic/issues/2179)
- [borg mailing list on the files cache](https://mail.python.org/pipermail/borgbackup/2023q2/002262.html)
- [Microsoft Graph: driveItem (cTag, eTag)](https://learn.microsoft.com/graph/api/resources/driveitem) and
  [driveItem delta](https://learn.microsoft.com/en-us/graph/api/driveitem-delta?view=graph-rest-1.0)
- [GCS: data validation and change detection](https://docs.cloud.google.com/storage/docs/data-validation) and
  [GCS JSON API: objects](https://docs.cloud.google.com/storage/docs/json_api/v1/objects)
