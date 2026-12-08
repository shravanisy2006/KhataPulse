"""Customer reliability, the "Call Today" queue, reminder tone, follow-up cadence
and the stop-credit guardrail."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from src import config
from src.reminders import format_inr

TONES = ("none", "gentle", "firm", "final")


def _behaviour_table(status: pd.DataFrame) -> pd.DataFrame:
    """Per-customer evidence count, average lateness, part-paid and disputed ratios.

    Evidence = settled invoices + open invoices already past due. Open invoices that
    are not yet due say nothing about behaviour, so they are excluded.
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
    return table.fillna({"avg_days_late": 0.0, "part_paid_ratio": 0.0, "disputed_ratio": 0.0})


def _shrunk_score(table: pd.DataFrame) -> pd.Series:
    """Weighted raw score, shrunk towards the neutral prior when history is thin."""
    cap = config.LATENESS_CAP_DAYS
    lateness = 1 - table["avg_days_late"].clip(upper=cap) / cap
    raw = (
        config.W_LATENESS * lateness
        + config.W_PARTIAL * (1 - table["part_paid_ratio"])
        + config.W_DISPUTE * (1 - table["disputed_ratio"])
    )
    n = table["evidence_invoices"]
    return ((n * raw + config.PRIOR_WEIGHT * config.PRIOR_SCORE) / (n + config.PRIOR_WEIGHT)).round(3)


def reliability_scores(status: pd.DataFrame) -> pd.DataFrame:
    """Score each customer from 0 (unreliable) to 1 (always on time).

    raw   = 0.60 * (1 - min(avg_days_late, 90) / 90)
          + 0.25 * (1 - part_paid_ratio)
          + 0.15 * (1 - disputed_ratio)
    score = (n * raw + 2 * 0.5) / (n + 2)   # shrink towards 0.5 when history is thin
    """
    table = _behaviour_table(status)
    table["reliability"] = _shrunk_score(table)
    pct = lambda col: (table[col] * 100).round().astype(int).astype(str) + "%"  # noqa: E731
    table["why"] = (
        "Avg "
        + table["avg_days_late"].round().astype(int).astype(str)
        + " days late; "
        + pct("part_paid_ratio")
        + " part-paid; "
        + pct("disputed_ratio")
        + " disputed; based on "
        + table["evidence_invoices"].astype(str)
        + " invoice(s)"
    )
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


def explain_priority(outstanding: float, days_overdue: int, reliability: float) -> str:
    """Plain-language breakdown of the priority score shown next to each customer."""
    if outstanding <= 0 or days_overdue <= 0:
        return "Not overdue yet, so not ranked for calling."
    risk = max(1.0 - reliability, config.RISK_FLOOR)
    return (
        f"₹{format_inr(round(outstanding))} outstanding × {days_overdue} days overdue "
        f"× risk {risk:.2f} (reliability {reliability:.2f})"
    )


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


QUEUE_COLUMNS = [
    "rank",
    "customer",
    "outstanding",
    "disputed_amount",
    "days_overdue",
    "max_age_days",
    "invoice_count",
    "oldest_invoice",
    "msmed_status",
    "reliability",
    "priority",
    "tone",
    "next_action",
    "advance",
]


def _dues_by_customer(open_inv: pd.DataFrame) -> pd.DataFrame:
    """Aggregate open invoices per customer; disputed money is kept separate."""
    undisputed = open_inv[~open_inv["disputed"]]
    oldest = open_inv.sort_values("age_days", ascending=False).groupby("customer").head(1)
    dues = pd.DataFrame(index=open_inv["customer"].unique())
    dues["outstanding"] = undisputed.groupby("customer")["balance"].sum()
    dues["disputed_amount"] = open_inv[open_inv["disputed"]].groupby("customer")["balance"].sum()
    dues["days_overdue"] = undisputed.groupby("customer")["days_overdue"].max()
    dues["max_age_days"] = open_inv.groupby("customer")["age_days"].max()
    dues["invoice_count"] = open_inv.groupby("customer").size()
    dues["oldest_invoice"] = oldest.set_index("customer")["invoice_id"]
    dues = dues.fillna({"outstanding": 0.0, "disputed_amount": 0.0})
    # A customer whose only dues are disputed has nothing to chase yet.
    dues["days_overdue"] = dues["days_overdue"].fillna(0).astype(int)
    dues["max_age_days"] = dues["max_age_days"].astype(int)
    return dues


def _vector_next_action(
    tone: pd.Series, age: pd.Series, overdue: pd.Series, msme_registered: bool
) -> np.ndarray:
    """Vectorised twin of `next_action` (kept identical by tests)."""
    escalate = "; consider MSME Samadhaan filing" if msme_registered else ""
    not_due = "No action — due in " + overdue.abs().astype(str) + " day(s)"
    near_limit = age.between(config.MSMED_WARNING_START_DAY, config.MSMED_LIMIT_DAYS)
    return np.select(
        [
            (tone == "none") & near_limit,
            tone == "none",
            tone == "gentle",
            tone == "firm",
            age > config.ESCALATE_AFTER_AGE_DAYS,
        ],
        [
            "Courtesy reminder now — 45-day limit is close",
            not_due,
            "Send gentle reminder; follow up in 7 days",
            "Call within 2 days; reminder every 5 days",
            f"Final notice now; pause new credit{escalate}",
        ],
        default="Call today; firm reminder every 3 days",
    )


def _add_decisions(queue: pd.DataFrame, msme_registered: bool) -> pd.DataFrame:
    """Priority, tone and next action for each customer row."""
    due, overdue = queue["outstanding"], queue["days_overdue"]
    age, rel = queue["max_age_days"], queue["reliability"]
    chase = (due > 0) & (overdue > 0)
    risk = np.maximum(1.0 - rel, config.RISK_FLOOR)
    queue["priority"] = np.where(chase, due * overdue * risk, 0.0).round(2)
    queue["tone"] = np.select(
        [
            ~chase,
            age > config.MSMED_LIMIT_DAYS,
            (overdue > config.FIRM_AFTER_OVERDUE_DAYS) | (rel < config.LOW_RELIABILITY),
        ],
        ["none", "final", "firm"],
        default="gentle",
    )
    queue["next_action"] = _vector_next_action(queue["tone"], age, overdue, msme_registered)
    only_disputed = (queue["outstanding"] <= 0) & (queue["disputed_amount"] > 0)
    queue.loc[only_disputed, "next_action"] = "Resolve the dispute before chasing payment"
    return queue


def build_call_queue(
    status: pd.DataFrame,
    reliability: pd.DataFrame,
    advances: pd.Series,
    msme_registered: bool,
) -> pd.DataFrame:
    """One row per customer with dues, ranked by priority (highest first)."""
    open_inv = status[status["is_open"]]
    if open_inv.empty:
        return pd.DataFrame(columns=QUEUE_COLUMNS)
    queue = _dues_by_customer(open_inv)
    rel = reliability.set_index("customer")["reliability"]
    queue["reliability"] = queue.index.map(rel).fillna(config.PRIOR_SCORE)
    queue["msmed_status"] = queue["max_age_days"].map(_window_label)
    queue = _add_decisions(queue, msme_registered)
    queue["advance"] = queue.index.map(advances).fillna(0.0) if len(advances) else 0.0
    queue = queue.sort_values(["priority", "outstanding"], ascending=False)
    queue.index.name = "customer"
    queue = queue.reset_index()
    queue.insert(0, "rank", range(1, len(queue) + 1))
    return queue[QUEUE_COLUMNS]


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


def _validate_credit_inputs(proposed_amount: float, base_limit: float) -> None:
    """Reject amounts that cannot be a real order or limit."""
    if not math.isfinite(proposed_amount) or proposed_amount <= 0:
        raise ValueError("Proposed order amount must be a positive number.")
    if proposed_amount > config.MAX_AMOUNT:
        raise ValueError("Proposed order amount is unrealistically large.")
    if not math.isfinite(base_limit) or base_limit <= 0:
        raise ValueError("Standard credit limit must be a positive number.")


@dataclass(frozen=True)
class _CreditFacts:
    """What we know about a customer's current dues."""

    is_known: bool
    score: float
    open_balance: float
    max_age: int
    overdue: int


def _credit_facts(customer: str, queue: pd.DataFrame, reliability: pd.DataFrame) -> _CreditFacts:
    rel_lookup = reliability.set_index("customer")["reliability"]
    row = queue[queue["customer"] == customer]
    is_known = customer in rel_lookup.index
    has_dues = len(row) > 0
    return _CreditFacts(
        is_known=is_known,
        score=float(rel_lookup[customer]) if is_known else config.PRIOR_SCORE,
        open_balance=float(row["outstanding"].sum() + row["disputed_amount"].sum()) if has_dues else 0.0,
        max_age=int(row["max_age_days"].max()) if has_dues else 0,
        overdue=int(row["days_overdue"].max()) if has_dues else 0,
    )


def _stop_reasons(facts: _CreditFacts, exposure: float, limit: float) -> list[str]:
    reasons = []
    if facts.max_age > config.HARD_STOP_AGE_DAYS:
        reasons.append(f"Has dues older than {config.HARD_STOP_AGE_DAYS} days ({facts.max_age} days).")
    if facts.overdue > config.HARD_STOP_OVERDUE_DAYS:
        reasons.append(f"Payment is {facts.overdue} days overdue (limit {config.HARD_STOP_OVERDUE_DAYS}).")
    if exposure > limit:
        reasons.append(f"Exposure ₹{exposure:,.0f} exceeds the limit of ₹{limit:,.0f}.")
    return reasons


def _caution_reasons(facts: _CreditFacts, exposure: float, limit: float) -> list[str]:
    reasons = []
    if exposure > config.CAUTION_UTILISATION * limit:
        reasons.append(f"Exposure uses {exposure / limit:.0%} of the limit — ask for part advance.")
    if facts.score < config.LOW_RELIABILITY:
        reasons.append(f"Low reliability score ({facts.score:.2f}) — prefer part cash.")
    if facts.overdue > 0:
        reasons.append(f"Already {facts.overdue} day(s) overdue on existing dues.")
    return reasons


def check_credit(
    customer: str,
    proposed_amount: float,
    base_limit: float,
    queue: pd.DataFrame,
    reliability: pd.DataFrame,
) -> CreditDecision:
    """Decide whether a new credit sale is safe before it happens (STOP > CAUTION > OK)."""
    _validate_credit_inputs(proposed_amount, base_limit)
    facts = _credit_facts(customer, queue, reliability)
    limit = credit_limit_for(facts.score, base_limit)
    exposure = round(facts.open_balance + proposed_amount, 2)
    notes = [] if facts.is_known else ["New customer — no payment history, neutral score used."]

    if stop := _stop_reasons(facts, exposure, limit):
        return CreditDecision("STOP CREDIT", limit, exposure, facts.score, notes + stop)
    if caution := _caution_reasons(facts, exposure, limit):
        return CreditDecision("CAUTION", limit, exposure, facts.score, notes + caution)
    ok = f"Exposure ₹{exposure:,.0f} is within the limit of ₹{limit:,.0f}."
    return CreditDecision("OK TO EXTEND", limit, exposure, facts.score, notes + [ok])
