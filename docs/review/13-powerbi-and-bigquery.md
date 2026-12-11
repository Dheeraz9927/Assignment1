# 13. Two short plans: Power BI incremental refresh, and BigQuery to ADLS Gen2

> Please write how you would approach both, the first questions you would ask the client, the risks you see and
> how you would check the result. A short plan for each is enough, and it does not need to come from a past project.

I have not done either of these in a client project. These plans are how I would approach them, from the product
documentation and the same habits as the rest of this repository: measure before changing, keep a way back, and
prove the result by comparing numbers rather than by looking at a report.

---

## A. Power BI incremental refresh

### Approach

1. **Measure the current refresh**: duration, rows per table, failures over the last weeks, and which tables
   dominate. Usually one or two fact tables account for most of the time. Only those need incremental refresh;
   small dimensions stay on full refresh.
2. **Make the date filter fold to the source.**
   - Add the `RangeStart` and `RangeEnd` parameters (Date/Time) in Power Query, and filter the fact table on one
     date column with `>= RangeStart` and `< RangeEnd`. One bound is open, so a row on the boundary lands in exactly
     one partition.
   - Check in the source's query log, or with *View Native Query*, that the filter reaches the source as a `WHERE`
     clause. If it doesn't fold, every partition reads the whole table, and the refresh gets slower, not faster.
   - If the source stores the date as an integer key (`yyyymmdd`), convert the parameters in the filter, not the
     column, so the filter still folds.
3. **Set the policy.**
   - Archive window (for example 5 years) and refresh window (for example the last 10 days).
   - "Only refresh complete days", so a half-loaded day is not stored as final.
   - "Detect data changes", if the source has a reliable last-modified column. Then only partitions whose maximum
     last-modified value changed are refreshed.
4. **Plan the first load.** The first refresh in the service builds every partition, and on a large table it can
   run into the refresh time limit. With Premium, PPU or Fabric capacity, I would publish the policy, then build
   the historical partitions in batches through the XMLA endpoint (SSMS or Tabular Editor) before turning on the
   schedule.
5. **Change how changes are deployed.** Once the policy is in the service, republishing the model from Desktop
   replaces it and forces a full reload, and the `.pbix` can no longer be downloaded with its data. Model changes
   would go out as metadata only (ALM Toolkit or Tabular Editor over XMLA, or deployment pipelines).

### First questions to the client

- **Source:** which database or service, and can it filter by date efficiently (an index or partitioning on that
  column)? Is there an on-premises gateway in the path?
- **Changes:** how far back can rows change after they are first loaded (late invoices, restatements,
  corrections)? Are rows ever deleted? Is there a reliable last-modified column?
- **Size and speed:** rows and growth per month of the largest tables; current refresh time; required freshness
  (daily, hourly, near real time).
- **Licence:** Pro, Premium Per User, or Premium/Fabric capacity? This decides whether the XMLA endpoint, hybrid
  tables and larger models are available.
- **Model dependencies:** calculated tables or columns that need the whole table, and any dataflows upstream.
- **Change process:** who publishes changes to the model, and how?

### Risks

| Risk | What happens | Mitigation |
|---|---|---|
| The filter does not fold | Every partition reads the full table, so refresh time goes up | Check the native query and the source query log before publishing |
| Changes older than the refresh window | Corrected rows stay wrong in the model, silently | Set the window from the client's answer about late changes; a periodic, scheduled refresh of older partitions (XMLA) |
| Deletes | Deleted rows stay in historical partitions | A soft-delete flag in the source, or a periodic full refresh of affected years |
| First load times out | No partitions, or a partly loaded model | Build the partitions in batches over XMLA |
| Republishing from Desktop | Full reload, possibly during business hours | Metadata-only deployment |
| Time zone at partition boundaries | Rows around midnight in the wrong day, or in no partition | Use one time zone for the date column and the parameters; test rows at 23:59 and 00:00 |
| Load on the source | Many partition queries in parallel | Limit refresh parallelism; schedule outside peak hours |

### How I would check the result

- **Same numbers before and after.**
  - Before switching, record row counts and sums of the main measures per month from the old model, and the same
    numbers from the source with SQL.
  - After the first incremental load, compare all three, month by month, with a DAX query over XMLA (or DAX
    Studio). Any difference is a defect, not a rounding issue.
- **Partitions as designed.** List the partitions and their last refresh time (SSMS or the `TMSCHEMA_PARTITIONS`
  DMV) after a scheduled refresh: only the refresh window should have been refreshed.
- **Changes are picked up.** In a test copy of the source:
  - change one row inside the refresh window, one outside it, and delete one;
  - refresh, and confirm that the first change appears and the other two behave as the policy says.
- **The goal was met.** Compare refresh duration and source load over two weeks before and after.

---

## B. Moving data from BigQuery to ADLS Gen2

### Approach

1. **Inventory**: tables, sizes, partitioning, nested and repeated fields, views, and how often each table changes.
   This decides between a one-off copy and an ongoing sync, and it gives the number that drives cost: the bytes
   leaving Google Cloud.
2. **Export in BigQuery, copy in bulk, don't stream rows through a connector.**
   - Export each table, or each date partition, to Parquet in a Google Cloud Storage bucket. Use extract jobs, or
     `EXPORT DATA` with a query when columns need converting, with a wildcard URI so large tables split into many
     files.
   - Copy the bucket to ADLS Gen2 with AzCopy, which can read from Google Cloud Storage, or with Azure Data
     Factory.
   - Reading large tables row by row through the BigQuery API is slower, and harder to restart.
3. **Export a consistent snapshot**: export from a table snapshot, or with `FOR SYSTEM_TIME AS OF` at one
   timestamp, so a table that changes during a long export doesn't arrive half old and half new.
4. **Layout on ADLS:** `raw/bigquery/<dataset>/<table>/dt=YYYY-MM-DD/part-*.parquet`, with the snapshot timestamp
   and the source row count written next to it. Convert to Delta tables only if the consumers (Databricks, Fabric,
   Synapse) need them.
5. **For an ongoing sync**, export only new or changed partitions using a watermark, and keep each step
   idempotent: rerunning an export for a date replaces that date's folder. The same habit as the indexer in this
   repository: a run that fails halfway is simply run again.
6. **Credentials and access:**
   - On Google Cloud, a service account with read access to the datasets and write access to one bucket.
   - On Azure, a managed identity with write access to one container.
   - No keys in code, and the bucket emptied after each copy.

### First questions to the client

- **Scope:** one-off migration, or ongoing? If ongoing, how fresh does the copy need to be, and do updates and
  deletes need to arrive too?
- **Volume:** total size, largest table, daily change.
- **Regions:** which regions on each side? This affects egress cost and data-residency rules.
- **Consumers:** who reads the data in Azure, and with what (Synapse, Databricks, Fabric, Power BI)? This decides
  Parquet vs Delta and the folder layout.
- **Sensitive data:** personal data, or other regulated data, and is masking needed before it leaves BigQuery?
- **Schema:** nested or repeated fields, `NUMERIC`/`BIGNUMERIC`, `GEOGRAPHY`, `JSON`, `DATETIME` vs `TIMESTAMP`.
  Do the consumers expect them flattened?
- **Views:** are any tables really views or materialised views? Those have to be exported as queries.
- **Budget:** what is the budget for egress and storage, and who owns the credentials on both sides?

### Risks

| Risk | What happens | Mitigation |
|---|---|---|
| Egress cost | The largest line on the bill: every byte leaving Google Cloud is charged | Estimate from the inventory before starting (bytes × current egress price); export compressed Parquet; copy once, not per consumer |
| Type changes | `NUMERIC` precision, `TIMESTAMP` vs `DATETIME` time zones, nested arrays and `GEOGRAPHY` change meaning or fail downstream | A type mapping agreed with the consumers; a test table containing every type, round-tripped first |
| Inconsistent snapshot | A table changes during the export | Export from a snapshot or at one timestamp |
| Partial copies | A failed copy leaves half a folder that looks complete | One folder per table or partition, written then marked complete with a manifest; consumers read only complete folders |
| Schema drift (ongoing sync) | A new column in BigQuery breaks the readers | Compare the schema on every run; fail loudly, don't drop the column |
| Access too wide | A key that can read every dataset, left in a pipeline | Least-privilege identities, no keys in code, the bucket emptied after copying |

### How I would check the result

For each table, or each partition, compute the same reconciliation numbers on both sides, store them, and compare:

- row count;
- for each numeric column: sum, min and max;
- for each column: count of NULLs;
- for key columns: count of distinct values;
- for date columns: min, max, and rows per day.

On the BigQuery side this is one query per table. On the Azure side it is the same query in Spark or Synapse over
the Parquet files. Then:

- **File level:** AzCopy's MD5 check, so that files arrive intact.
- **Row level:** a random sample of keys (for example 1,000 per table), with every column compared, after the agreed
  type mapping.
- **Types:** the round-tripped test table with every BigQuery type, compared value by value.
- **Done means** zero differences in the reconciliation table for every table, kept as a record of the migration.
  For an ongoing sync, the same check runs after each load and fails the pipeline on a difference, like the release
  gate in this repository.
