"""Per-call LLM usage log and a report that explains a change in cost between two periods (docs/review/12-cost-doubled.md).

Every model call made for a user request is logged to `llm_usage`: which path (ask / agent) and purpose, which model,
prompt and completion tokens, whether the local cache answered it, how many chunks were in the prompt, the release
that served it. Logging is best effort: a failed write is reported on stderr and never fails the user's request
(unlike the tool audit, which fails closed - that one is a security record, this one is accounting).

The report splits the cost of a period into factors that multiply:

    cost = requests x model calls per request x cost per call
    cost per call = (1 - cache share) x tokens per call priced at the model mix

so a doubling shows up as, say, "requests x1.05, calls per request x1.0, prompt tokens per call x1.6, cache x1.25,
model prices x1.0", and then broken down by path, purpose and model to say where it happened.
"""

from __future__ import annotations

import math
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import yaml

from docassist.config import ROOT, get_settings

PRICES_PATH = ROOT / "eval" / "prices.yaml"


def record(request_id: str, path: str, purpose: str, model: str, usage: dict | None, *, user_id: str | None = None,
           step: int = 0, chunks: int | None = None, prompt_chars: int | None = None,
           latency_ms: float | None = None) -> None:
    s = get_settings()
    if not s.usage_log:
        return
    u = usage or {}
    try:
        from docassist.db.conn import owner_conn

        with owner_conn() as conn:
            conn.execute(
                "INSERT INTO llm_usage (request_id, path, purpose, step, user_id, release, model, prompt_tokens, "
                "completion_tokens, cached, chunks, prompt_chars, latency_ms) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (request_id, path, purpose, step, user_id, s.release, model, int(u.get("prompt_tokens") or 0),
                 int(u.get("completion_tokens") or 0), bool(u.get("cached")), chunks, prompt_chars, latency_ms))
    except Exception as e:  # accounting must not take the service down
        print(f"llm_usage write failed: {e}", file=sys.stderr)


def prompt_chars(messages: list[dict]) -> int:
    return sum(len(m.get("content") or "") for m in messages)


# ----------------------------------------------------------------------------- report
@dataclass
class Period:
    """Rows selected by release tag, or by a time range [start, end)."""
    label: str
    release: str | None = None
    start: str | None = None
    end: str | None = None

    def where(self) -> tuple[str, list]:
        if self.release:
            return "release = %s", [self.release]
        return "ts >= %s AND ts < %s", [self.start, self.end]


def load_prices(path: Path = PRICES_PATH) -> dict[str, dict[str, float]]:
    return yaml.safe_load(path.read_text())["models"]


def _price(prices: dict, model: str) -> tuple[float, float]:
    p = prices.get(model) or prices.get("default")
    if p is None:
        raise KeyError(f"no price for model {model!r} in {PRICES_PATH.name}")
    return p["input"] / 1e6, p["output"] / 1e6


def fetch(period: Period) -> list[dict]:
    from docassist.db.conn import owner_conn

    w, args = period.where()
    with owner_conn() as conn:
        cur = conn.execute(f"SELECT request_id, path, purpose, step, model, prompt_tokens, completion_tokens, cached, "
                           f"chunks FROM llm_usage WHERE {w}", args)
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def summarise(rows: list[dict], prices: dict) -> dict:
    """Factors and breakdowns for one period. A cached call costs nothing (no model call was made)."""
    def cost(r: dict) -> float:
        if r["cached"]:
            return 0.0
        pin, pout = _price(prices, r["model"])
        return r["prompt_tokens"] * pin + r["completion_tokens"] * pout

    paid = [r for r in rows if not r["cached"]]
    requests = len({r["request_id"] for r in rows})
    total = sum(cost(r) for r in rows)
    pt = sum(r["prompt_tokens"] for r in paid)
    ct = sum(r["completion_tokens"] for r in paid)
    # the price of this period's tokens at a fixed reference model, to separate "more tokens" from "dearer tokens"
    by_tokens = sum(r["prompt_tokens"] * _price(prices, "default")[0] + r["completion_tokens"] *
                    _price(prices, "default")[1] for r in paid)
    out = {
        "requests": requests, "calls": len(rows), "paid_calls": len(paid), "cost": total,
        "calls_per_request": len(rows) / requests if requests else 0.0,
        "cache_share": 1 - len(paid) / len(rows) if rows else 0.0,
        "prompt_tokens_per_call": pt / len(paid) if paid else 0.0,
        "completion_tokens_per_call": ct / len(paid) if paid else 0.0,
        "ref_cost_per_paid_call": by_tokens / len(paid) if paid else 0.0,
        "price_index": total / by_tokens if by_tokens else 0.0,  # 1.0 = everything at the reference price
        "cost_per_request": total / requests if requests else 0.0,
    }
    chunks = [r["chunks"] for r in rows if r["purpose"] == "answer" and r["chunks"] is not None]
    out["chunks_per_answer"] = sum(chunks) / len(chunks) if chunks else None
    agent_steps: dict[str, int] = defaultdict(int)
    for r in rows:
        if r["path"] == "agent":
            agent_steps[r["request_id"]] += 1
    steps = sorted(agent_steps.values())
    out["agent_calls_per_request"] = {"n": len(steps), "mean": sum(steps) / len(steps) if steps else None,
                                      "max": steps[-1] if steps else None}
    for key in ("path", "purpose", "model"):
        groups: dict[str, dict] = defaultdict(lambda: {"cost": 0.0, "calls": 0, "prompt_tokens": 0, "requests": set()})
        for r in rows:
            g = groups[r[key]]
            g["cost"] += cost(r)
            g["calls"] += 1
            g["prompt_tokens"] += 0 if r["cached"] else r["prompt_tokens"]
            g["requests"].add(r["request_id"])
        out[f"by_{key}"] = {k: {"cost": v["cost"], "calls": v["calls"], "prompt_tokens": v["prompt_tokens"],
                                "requests": len(v["requests"])} for k, v in groups.items()}
    return out


def compare(a: dict, b: dict) -> dict:
    """Ratios B/A of each factor; the factors multiply to the cost ratio. `share` is each factor's part of the
    change on a log scale (sums to 1), so 'which change explains most of the increase' has one answer."""
    def ratio(x: float, y: float) -> float:
        return y / x if x else float("nan")

    unpaid_a, unpaid_b = 1 - a["cache_share"], 1 - b["cache_share"]
    factors = {
        "requests": ratio(a["requests"], b["requests"]),
        "model calls per request": ratio(a["calls_per_request"], b["calls_per_request"]),
        "share of calls not served by the cache": ratio(unpaid_a, unpaid_b),
        "tokens per paid call (at a fixed price)": ratio(a["ref_cost_per_paid_call"], b["ref_cost_per_paid_call"]),
        "model price mix": ratio(a["price_index"], b["price_index"]),
    }
    total = ratio(a["cost"], b["cost"])
    log_total = math.log(total) if total and total > 0 and total != 1 else None
    shares = {k: (math.log(v) / log_total if log_total and v > 0 else 0.0) for k, v in factors.items()}
    breakdown = {}
    for key in ("path", "purpose", "model"):
        names = sorted(set(a[f"by_{key}"]) | set(b[f"by_{key}"]))
        inc = b["cost"] - a["cost"]
        breakdown[key] = {n: {"cost_a": a[f"by_{key}"].get(n, {}).get("cost", 0.0),
                              "cost_b": b[f"by_{key}"].get(n, {}).get("cost", 0.0)} for n in names}
        for v in breakdown[key].values():
            v["share_of_increase"] = (v["cost_b"] - v["cost_a"]) / inc if inc else 0.0
    return {"cost_ratio": total, "factors": factors, "log_shares": shares, "breakdown": breakdown}


def _r(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.2f}"


def report_md(a_label: str, b_label: str, a: dict, b: dict, cmp: dict, scale: float = 1000.0) -> str:
    """Markdown summary; costs are shown per `scale` requests of period A's size for readability."""
    lines = [f"**Cost {a_label} → {b_label}: ×{cmp['cost_ratio']:.2f}** "
             f"(${a['cost_per_request'] * scale:.3f} → ${b['cost_per_request'] * scale:.3f} per {scale:,.0f} requests)",
             "", "| Factor | " + a_label + " | " + b_label + " | ×change | share of the change |", "|---|---|---|---|---|"]
    vals = {
        "requests": (a["requests"], b["requests"]),
        "model calls per request": (a["calls_per_request"], b["calls_per_request"]),
        "share of calls not served by the cache": (1 - a["cache_share"], 1 - b["cache_share"]),
        "tokens per paid call (at a fixed price)": (a["prompt_tokens_per_call"], b["prompt_tokens_per_call"]),
        "model price mix": (a["price_index"], b["price_index"]),
    }
    for k, f in cmp["factors"].items():
        va, vb = vals[k]
        lines.append(f"| {k} | {va:,.2f} | {vb:,.2f} | ×{f:.2f} | {cmp['log_shares'][k]:.0%} |")
    lines += ["", "(The tokens row shows prompt tokens per paid call; its ×change also includes completion tokens.)",
              "", f"Chunks per answer prompt: {_r(a['chunks_per_answer'])} → {_r(b['chunks_per_answer'])}; "
              f"agent model calls per agent request: {_r(a['agent_calls_per_request']['mean'])} → "
              f"{_r(b['agent_calls_per_request']['mean'])} (max {a['agent_calls_per_request']['max']} → "
              f"{b['agent_calls_per_request']['max']})", ""]
    for key in ("path", "purpose", "model"):
        lines += [f"| by {key} | cost {a_label} | cost {b_label} | share of the increase |", "|---|---|---|---|"]
        for n, v in cmp["breakdown"][key].items():
            lines.append(f"| {n} | ${v['cost_a']:.4f} | ${v['cost_b']:.4f} | {v['share_of_increase']:.0%} |")
        lines.append("")
    return "\n".join(lines)
