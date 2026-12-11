"""Questions without identifiers: the document is described, not named.

Every question in eval/questions.jsonl names an exact identifier (HR-POL-724, INC-48213), which keyword search
always finds. Here each question picks out one document by what it is about, in words that differ from the page:
"the API that takes card payments" instead of "payments-api", "a security certificate that had run out" instead of
"an expired TLS certificate". The vector index has to make the match.

A question is kept only if it passes four automatic checks (`leak_checks`):
  1. no identifier-like token (anything with a digit, apart from years and day numbers in a date);
  2. the answer does not appear in it (every accepted answer form is checked);
  3. it shares no run of four words with the document, so it is not a copied sentence;
  4. the description fits exactly one document in the corpus: the attributes it uses are unique, checked over the
     whole generated corpus, so the answer is determined.

Built from the seeded generator, so the set is reproducible and needs no new documents.
"""

from __future__ import annotations

import random
import re
from collections import Counter

from docassist.data.generate import Generator, money_m

SERVICE = {
    "payments-api": "the API that takes card payments",
    "checkout-web": "the website where customers complete their purchase",
    "search-indexer": "the job that builds our search index",
    "auth-service": "the sign-in service",
    "notification-hub": "the service that sends alerts and messages to users",
    "billing-worker": "the background job that produces customer bills",
    "inventory-sync": "the job that keeps stock levels in step between systems",
    "reporting-etl": "the pipeline that loads data for reports",
    "mobile-gateway": "the entry point for our phone apps",
    "media-transcoder": "the service that converts video and audio files",
    "ledger-core": "the core accounting system",
    "pricing-engine": "the service that works out prices",
}
CAUSE = {
    "an expired TLS certificate on the load balancer": "a security certificate that had run out",
    "a database connection pool exhausted by a retry storm": "too many repeated attempts using up every database "
                                                            "connection",
    "a misconfigured feature flag rolled out to all regions": "a wrongly set switch that went live everywhere at once",
    "a memory leak introduced in the latest release": "the newest version slowly eating up memory",
    "a DNS change that was propagated without a rollback plan": "a name-server update pushed out with no way back",
    "disk saturation on the primary database replica": "the main database copy running out of disk capacity",
    "an upstream vendor API returning malformed responses": "a supplier's interface sending back broken data",
    "a schema migration that locked a hot table": "a table structure change that blocked a busy table",
}
STACK = {
    "Python and Postgres": "written in Python with a Postgres database",
    "Go and Kafka": "using Go with a Kafka message stream",
    "TypeScript and DynamoDB": "written in TypeScript on DynamoDB",
    "Java and Cassandra": "a Java system on Cassandra",
    "Rust and Redis": "built in Rust with Redis",
    "Kotlin and BigQuery": "written in Kotlin with BigQuery for data",
}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]

_INCIDENT = re.compile(r"Incident (\S+) occurred on (\w+) (\d+), (\d{4}) and affected ([\w-]+)\. The root cause was "
                       r"(.+?)\. Total downtime was (\d+) minutes\. The incident owner was ([\w ]+?)\.")
_RUNBOOK = re.compile(r"Runbook (\S+) describes operations for ([\w-]+)\. The on-call rotation is owned by the "
                      r"(\w+) squad\. Pages are escalated to the engineering manager after (\d+) minutes")
_POLICY = re.compile(r"Under HR policy (\S+), employees in the ([\w ]+?) office receive (\d+) weeks of paid parental "
                     r"leave and (\d+) days of annual leave")
_VENDOR = re.compile(r"Vendor agreement (\S+) with ([\w ]+?) guarantees ([\d.]+) percent uptime\. Each missed month "
                     r"triggers a service credit of (\d+) percent")
_SPEC = re.compile(r"Project (\S+) has an approved budget of \$([\d.]+) million\. The project is led by ([\w ]+?) and "
                   r"is built on ([\w ]+?)\. The target launch date is (\w+) (\d+), (\d{4})")


def _facts(g: Generator) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {k: [] for k in ("incident", "runbook", "policy", "vendor", "spec")}
    for d in g.docs:
        text = " ".join(d.body.split())
        for kind, rx in (("incident", _INCIDENT), ("runbook", _RUNBOOK), ("policy", _POLICY), ("vendor", _VENDOR),
                         ("spec", _SPEC)):
            m = rx.search(text)
            if m:
                out[kind].append({"doc": d, "g": m.groups()})
    return out


def _unique(rows: list[dict], key) -> list[dict]:
    counts = Counter(key(r) for r in rows)
    return [r for r in rows if counts[key(r)] == 1]


def candidates(g: Generator) -> list[dict]:
    """Every question that a unique description makes possible, before the leak checks."""
    f = _facts(g)
    out = []
    # incidents: service + cause + month -> downtime
    for r in _unique(f["incident"], lambda r: (r["g"][4], r["g"][5], r["g"][1], r["g"][3])):
        _id, mon, _day, yr, svc, cause, mins, _owner = r["g"]
        out.append({"doc": r["doc"], "kind": "incident",
                    "question": f"In {mon} {yr}, {SERVICE[svc]} went down because of {CAUSE[cause]}. "
                                f"How long was it out of action?",
                    "answer": f"{mins} minutes", "must_include": [[f"{mins} min", f"{mins}-min"]],
                    "answer_values": [mins]})
    # runbooks: service + squad -> escalation minutes
    for r in _unique(f["runbook"], lambda r: (r["g"][1], r["g"][2])):
        _id, svc, adj, esc = r["g"]
        out.append({"doc": r["doc"], "kind": "runbook",
                    "question": f"The {adj} team carries the pager for {SERVICE[svc]}. If nobody responds to an "
                                f"alert, how long is it before their manager gets called?",
                    "answer": f"{esc} minutes", "must_include": [[f"{esc} min", f"{esc}-min"]],
                    "answer_values": [esc]})
    # HR policies: city + annual leave -> parental leave
    for r in _unique(f["policy"], lambda r: (r["g"][1], r["g"][3])):
        _id, city, weeks, days = r["g"]
        out.append({"doc": r["doc"], "kind": "policy",
                    "question": f"People based in {city} get {days} days of holiday a year. How much paid time "
                                f"off do they get when they have a baby?",
                    "answer": f"{weeks} weeks", "must_include": [[f"{weeks} week", f"{weeks}-week"]],
                    "answer_values": [weeks]})
    # vendor agreements: supplier + uptime -> service credit
    for r in _unique(f["vendor"], lambda r: (r["g"][1], r["g"][2])):
        _id, vendor, up, pen = r["g"]
        out.append({"doc": r["doc"], "kind": "vendor",
                    "question": f"{vendor} promised us {up}% availability. What do we get back for each month "
                                f"they fall short?",
                    "answer": f"{pen} percent", "must_include": [[f"{pen} percent", f"{pen}%"]],
                    "answer_values": [pen]})
    # project specs: stack + lead -> budget
    for r in _unique(f["spec"], lambda r: (r["g"][3], r["g"][2])):
        _id, budget, lead, stack, _m, _d, _y = r["g"]
        out.append({"doc": r["doc"], "kind": "spec",
                    "question": f"{lead} runs a project {STACK[stack]}. How much money was signed off for it?",
                    "answer": f"${budget} million", "must_include": [money_m(float(budget))[1]],
                    "answer_values": [budget]})
    return out


_TOKEN = re.compile(r"[A-Za-z0-9]+(?:[-.][A-Za-z0-9]+)*")
_WORD = re.compile(r"[a-z0-9]+")


def leak_checks(item: dict, doc_text: str, all_ids: set[str]) -> list[str]:
    """Reasons the question is not acceptable (empty = passes)."""
    q = item["question"]
    problems = []
    # 1. identifiers: a token with letters and digits (INC-48213, HR-POL-724), or a number that is the numeric part
    #    of an identifier in the corpus (724). Other plain numbers (a year, days of holiday, an uptime) are allowed.
    for tok in _TOKEN.findall(q):
        has_digit, has_alpha = any(c.isdigit() for c in tok), any(c.isalpha() for c in tok)
        if has_digit and (has_alpha or tok in all_ids):
            problems.append(f"identifier-like token {tok}")
    # 2. the answer
    low = q.lower()
    for v in item["answer_values"]:
        if re.search(rf"(?<![\d.]){re.escape(str(v))}(?![\d.])", low):
            problems.append(f"answer value {v} in the question")
    for alts in item["must_include"]:
        for a in alts:
            if re.search(rf"(?<![\w.]){re.escape(a.lower())}(?![\w])", low):
                problems.append(f"answer form '{a}' in the question")
    # 3. no copied 4-word run from the document
    qw, dw = _WORD.findall(low), _WORD.findall(doc_text.lower())
    grams = {tuple(dw[i:i + 4]) for i in range(len(dw) - 3)}
    copied = [" ".join(qw[i:i + 4]) for i in range(len(qw) - 3) if tuple(qw[i:i + 4]) in grams]
    if copied:
        problems.append(f"copies '{copied[0]}' from the document")
    return problems


def identifier_parts(g: Generator) -> set[str]:
    """Every identifier in the corpus and its numeric part: INC-48213 -> {inc-48213, 48213}."""
    out: set[str] = set()
    for d in g.docs:
        for tok in _TOKEN.findall(d.title):
            if any(c.isdigit() for c in tok) and any(c.isalpha() for c in tok):
                out |= {tok, *(p for p in re.split(r"[-.]", tok) if p.isdigit())}
    return out


def paraphrase_items(seed: int = 42, per_kind: int = 8, start: int = 1) -> tuple[list[dict], dict]:
    """The paraphrased set: up to `per_kind` questions of each kind that pass every check, each asked by a user who
    may open the document. Returns (items, stats)."""
    from docassist.ingest.acl import effective_acl

    g = Generator(seed)
    g.make_identity()
    g.make_all_docs()
    flat = g.flatten()
    acl = g.acl_rules()
    rng = random.Random(seed + 77)
    all_ids = identifier_parts(g)
    cands = candidates(g)
    stats = {"candidates": len(cands), "rejected": Counter(), "kept": Counter()}
    by_kind: dict[str, list[dict]] = {}
    for c in cands:
        problems = leak_checks(c, c["doc"].body, all_ids)
        if problems:
            stats["rejected"][problems[0].split(" ")[0]] += 1
            continue
        by_kind.setdefault(c["kind"], []).append(c)
    items = []
    for kind in sorted(by_kind):
        pool = by_kind[kind]
        for c in rng.sample(pool, min(per_kind, len(pool))):
            d = c["doc"]
            allowed = set(effective_acl(d.doc_id, acl))
            readers = sorted(u for u in flat if flat[u] and set(flat[u]) & allowed)
            if not readers:
                continue
            items.append({"id": f"p{start + len(items):03d}", "user": rng.choice(readers), "question": c["question"],
                          "expected_answer": c["answer"], "expected_doc_ids": [d.doc_id],
                          "must_include": c["must_include"], "must_not_include": [], "type": "factual",
                          "paraphrase_kind": kind})
            stats["kept"][kind] += 1
    stats = {"candidates": stats["candidates"], "rejected": dict(stats["rejected"]), "kept": dict(stats["kept"])}
    return items, stats
