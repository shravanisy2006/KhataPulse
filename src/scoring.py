"""Customer reliability, the "Call Today" queue, reminder tone, follow-up cadence
and the stop-credit guardrail."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import pandas as pd

from src import config

TONES = ("none", "gentle", "firm", "final")


def reliability_scores(status: pd.DataFrame) -> pd.DataFrame:
    """Score each customer from 0 (unreliable) to 1 (always on time).

    raw   = 0.60 * (1 - min(avg_days_late, 90) / 90)
          + 0.25 * (1 - part_paid_ratio)
          + 0.15 * (1 - disputed_ratio)
    score = (n * raw + 2 * 0.5) / (n + 2)   # shrink towards 0.5 when history is thin

    Evidence (n) = settled invoices + open invoices already past due. Open invoices
    that are not yet due say nothing about behaviour, so they are excluded.
    """
    evidence = status[~status["is_open"] | (status["days_overdue"] > 0)]
    grouped = evidence.groupby("customer")
    table = pd.DataFrame(
        {
            "evidence_invoices": grouped.size(),
            "avg_days_late": grouped["days_late"].mean(),
            "part_paid_ratio": grouped["part_paid"].mean(),
        }
    )
    table["disputed_ratio"] = status.groupby("customer")["disputed"].mean()
    table = table.reindex(status["customer"].unique())
    table["evidence_invoices"] = table["evidence_invoices"].fillna(0).astype(int)
    table = table.fillna({"avg_days_late": 0.0, "part_paid_ratio": 0.0, "disputed_ratio": 0.0})

    lateness = 1 - table["avg_days_late"].clip(upper=config.LATENESS_CAP_DAYS) / config.LATENESS_CAP_DAYS
    raw = (
        config.W_LATENESS * lateness
        + config.W_PARTIAL * (1 - table["part_paid_ratio"])
        + config.W_DISPUTE * (1 - table["disputed_ratio"])
    )
    n = table["evidence_invoices"]
    table["reliability"] = (
        (n * raw + config.PRIOR_WEIGHT * config.PRIOR_SCORE) / (n + config.PRIOR_WEIGHT)
    ).round(3)
    table["why"] = [
        f"Avg {late:.0f} days late; {part:.0%} part-paid; {disp:.0%} disputed; "
        f"based on {count} invoice(s)"
        for late, part, disp, count in zip(
            table["avg_days_late"], table["part_paid_ratio"], table["disputed_ratio"], n,
            strict=True,
        )
    ]
    table.index.name = "customer"
    return table.reset_index()


def priority_score(outstanding: float, days_overdue: float, reliability: float) -> float:
    """priority = outstanding * days_overdue * (1 - reliability).

    Not-yet-due or zero balances score 0. (1 - reliability) is floored at 0.05 so a
    large, very overdue bill from a usually-reliable buyer never disappears.
    """
    if outstanding <= 0 or days_overdue <= 0:
        return 0.0
    risk = max(1.0 - reliability, config.RISK_FLOOR)
    return round(outstanding * days_overdue * risk, 2)


def choose_tone(max_age_days: int, days_overdue: int, reliability: float) -> str:
    """Deterministic reminder tone."""
    if days_overdue <= 0:
        return "none"
    if max_age_days > config.MSMED_LIMIT_DAYS:
        return "final"
    if days_overdue > config.FIRM_AFTER_OVERDUE_DAYS or reliability < config.LOW_RELIABILITY:
        return "firm"
    return "gentle"


def next_action(tone: str, max_age_days: int, days_overdue: int, msme_registered: bool) -> str:
    """Recommended follow-up cadence for a customer."""
    if tone == "none":
        if config.MSMED_WARNING_START_DAY <= max_age_days <= config.MSMED_LIMIT_DAYS:
            return "Courtesy reminder now — 45-day limit is close"
        return f"No action — due in {abs(days_overdue)} day(s)"
    if tone == "gentle":
        return "Send gentle reminder; follow up in 7 days"
    if tone == "firm":
        return "Call within 2 days; reminder every 5 days"
    if max_age_days > config.ESCALATE_AFTER_AGE_DAYS:
        escalate = "; consider MSME Samadhaan filing" if msme_registered else ""
        return f"Final notice now; pause new credit{escalate}"
    return "Call today; firm reminder every 3 days"


def build_call_queue(
    status: pd.DataFrame,
    reliability: pd.DataFrame,
    advances: pd.Series,
    msme_registered: bool,
) -> pd.DataFrame:
    """One row per customer with dues, ranked by priority (highest first)."""
    open_inv = status[status["is_open"]]
    if open_inv.empty:
        return pd.DataFrame(
            columns=["rank", "customer", "outstanding", "disputed_amount", "days_overdue",
                     "max_age_days", "invoice_count", "oldest_invoice", "msmed_status",
                     "reliability", "priority", "tone", "next_action", "advance"]
        )
    undisputed = open_inv[~open_inv["disputed"]]
    oldest = open_inv.sort_values("age_days", ascending=False).groupby("customer").head(1)

    queue = pd.DataFrame(index=open_inv["customer"].unique())
    queue["outstanding"] = undisputed.groupby("customer")["balance"].sum()
    queue["disputed_amount"] = open_inv[open_inv["disputed"]].groupby("customer")["balance"].sum()
    queue["days_overdue"] = undisputed.groupby("customer")["days_overdue"].max()
    queue["max_age_days"] = open_inv.groupby("customer")["age_days"].max()
    queue["invoice_count"] = open_inv.groupby("customer").size()
    queue["oldest_invoice"] = oldest.set_index("customer")["invoice_id"]
    queue = queue.fillna({"outstanding": 0.0, "disputed_amount": 0.0})
    # A customer whose only dues are disputed has nothing to chase yet.
    queue["days_overdue"] = queue["days_overdue"].fillna(0).astype(int)
    queue["max_age_days"] = queue["max_age_days"].astype(int)

    rel = reliability.set_index("customer")["reliability"]
    queue["reliability"] = queue.index.map(rel).fillna(config.PRIOR_SCORE)
    queue["msmed_status"] = queue["max_age_days"].map(_window_label)
    queue["priority"] = [
        priority_score(o, d, r)
        for o, d, r in zip(queue["outstanding"], queue["days_overdue"], queue["reliability"], strict=True)
    ]
    queue["tone"] = [
        choose_tone(a, d, r)
        for a, d, r in zip(queue["max_age_days"], queue["days_overdue"], queue["reliability"], strict=True)
    ]
    queue.loc[queue["outstanding"] <= 0, "tone"] = "none"
    queue["next_action"] = [
        next_action(t, a, d, msme_registered)
        for t, a, d in zip(queue["tone"], queue["max_age_days"], queue["days_overdue"], strict=True)
    ]
    queue.loc[(queue["outstanding"] <= 0) & (queue["disputed_amount"] > 0), "next_action"] = (
        "Resolve the dispute before chasing payment"
    )
    queue["advance"] = queue.index.map(advances).fillna(0.0) if len(advances) else 0.0
    queue = queue.sort_values(["priority", "outstanding"], ascending=False)
    queue.index.name = "customer"
    queue = queue.reset_index()
    queue.insert(0, "rank", range(1, len(queue) + 1))
    return queue


def _window_label(max_age_days: int) -> str:
    if max_age_days > config.MSMED_LIMIT_DAYS:
        return "Breached"
    if max_age_days >= config.MSMED_WARNING_START_DAY:
        return "Approaching"
    return "Within"


@dataclass(frozen=True)
class CreditDecision:
    """Result of the stop-credit guardrail."""

    verdict: str  # "STOP CREDIT" | "CAUTION" | "OK TO EXTEND"
    credit_limit: float
    exposure: float
    reliability: float
    reasons: list[str] = field(default_factory=list)


def credit_limit_for(reliability: float, base_limit: float) -> float:
    """Reliability-adjusted limit: base * (0.25 + 1.25 * score)."""
    span = config.LIMIT_MAX_MULTIPLIER - config.LIMIT_MIN_MULTIPLIER
    return round(base_limit * (config.LIMIT_MIN_MULTIPLIER + span * reliability), 2)


def check_credit(
    customer: str,
    proposed_amount: float,
    base_limit: float,
    queue: pd.DataFrame,
    reliability: pd.DataFrame,
) -> CreditDecision:
    """Decide whether a new credit sale is safe before it happens."""
    if not math.isfinite(proposed_amount) or proposed_amount <= 0:
        raise ValueError("Proposed order amount must be a positive number.")
    if proposed_amount > config.MAX_AMOUNT:
        raise ValueError("Proposed order amount is unrealistically large.")
    if not math.isfinite(base_limit) or base_limit <= 0:
        raise ValueError("Standard credit limit must be a positive number.")

    rel_lookup = reliability.set_index("customer")["reliability"]
    row = queue[queue["customer"] == customer]
    is_known = customer in rel_lookup.index
    score = float(rel_lookup[customer]) if is_known else config.PRIOR_SCORE
    open_balance = float(row["outstanding"].sum() + row["disputed_amount"].sum()) if len(row) else 0.0
    max_age = int(row["max_age_days"].max()) if len(row) else 0
    overdue = int(row["days_overdue"].max()) if len(row) else 0

    limit = credit_limit_for(score, base_limit)
    exposure = round(open_balance + proposed_amount, 2)
    notes = [] if is_known else ["New customer — no payment history, neutral score used."]

    stop: list[str] = []
    if max_age > config.HARD_STOP_AGE_DAYS:
        stop.append(f"Has dues older than {config.HARD_STOP_AGE_DAYS} days ({max_age} days).")
    if overdue > config.HARD_STOP_OVERDUE_DAYS:
        stop.append(f"Payment is {overdue} days overdue (limit {config.HARD_STOP_OVERDUE_DAYS}).")
    if exposure > limit:
        stop.append(f"Exposure ₹{exposure:,.0f} exceeds the limit of ₹{limit:,.0f}.")
    if stop:
        return CreditDecision("STOP CREDIT", limit, exposure, score, notes + stop)

    caution: list[str] = []
    if exposure > config.CAUTION_UTILISATION * limit:
        caution.append(f"Exposure uses {exposure / limit:.0%} of the limit — ask for part advance.")
    if score < config.LOW_RELIABILITY:
        caution.append(f"Low reliability score ({score:.2f}) — prefer part cash.")
    if overdue > 0:
        caution.append(f"Already {overdue} day(s) overdue on existing dues.")
    if caution:
        return CreditDecision("CAUTION", limit, exposure, score, notes + caution)

    ok = f"Exposure ₹{exposure:,.0f} is within the limit of ₹{limit:,.0f}."
    return CreditDecision("OK TO EXTEND", limit, exposure, score, notes + [ok])
