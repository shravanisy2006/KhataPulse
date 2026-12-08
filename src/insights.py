"""Today's plan: the three or four things the owner should do first, in plain words."""

from __future__ import annotations

import pandas as pd

from src import config
from src.reminders import format_inr_short


def _names(frame: pd.DataFrame) -> str:
    return ", ".join(frame["customer"].astype(str))


def call_first(queue: pd.DataFrame, top_n: int = config.PLAN_TOP_CALLS) -> str:
    """Who to call first and how much money that targets."""
    due = queue[queue["priority"] > 0].head(top_n)
    if due.empty:
        return "✅ Nothing is overdue today — no calls needed."
    return f"📞 Call {_names(due)} first — {format_inr_short(due['outstanding'].sum())} overdue between them."


def crossing_soon(status: pd.DataFrame, days: int = config.PLAN_LOOKAHEAD_DAYS) -> str | None:
    """Bills that will cross the 45-day MSMED limit within the next `days` days."""
    open_bills = status[status["is_open"] & ~status["disputed"]]
    soon = open_bills[open_bills["msmed_days_left"].between(0, days)]
    if soon.empty:
        return None
    return (
        f"⏱️ {len(soon)} bill(s) worth {format_inr_short(soon['balance'].sum())} cross the "
        f"45-day limit within {days} days — send reminders now."
    )


def stop_credit(queue: pd.DataFrame) -> str | None:
    """Customers who should not get new credit until old dues are cleared."""
    risky = queue[
        (queue["max_age_days"] > config.HARD_STOP_AGE_DAYS)
        | (queue["days_overdue"] > config.HARD_STOP_OVERDUE_DAYS)
    ]
    if risky.empty:
        return None
    return f"🛑 Pause new credit for {_names(risky)} — dues are too old or too overdue."


def disputes(queue: pd.DataFrame) -> str | None:
    """Disputed money that needs a conversation before it can be collected."""
    disputed = queue[queue["disputed_amount"] > 0]
    if disputed.empty:
        return None
    total = format_inr_short(disputed["disputed_amount"].sum())
    return f"⚖️ Resolve disputes with {_names(disputed)} ({total} on hold)."


def todays_plan(queue: pd.DataFrame, status: pd.DataFrame) -> list[str]:
    """Ordered action list for the top of the dashboard (always at least one line)."""
    if queue.empty:
        return ["✅ No dues outstanding."]
    lines = [call_first(queue), crossing_soon(status), stop_credit(queue), disputes(queue)]
    return [line for line in lines if line]


MSMED_BANDS = (
    ("Safe", "✅", "0–30 days", ("0-30",)),
    ("Watch", "⚠️", "31–45 days", ("31-45",)),
    ("MSMED breach", "⛔", "45+ days", ("46-90", "90+")),
)


def msmed_meter(status: pd.DataFrame) -> list[dict[str, object]]:
    """Open money in the Safe / Watch / Breach bands of the 45-day window (text + icon)."""
    open_bills = status[status["is_open"]]
    total = float(open_bills["balance"].sum()) or 1.0
    bands = []
    for label, icon, span, buckets in MSMED_BANDS:
        rows = open_bills[open_bills["bucket"].isin(buckets)]
        amount = float(rows["balance"].sum())
        bands.append(
            {
                "label": label,
                "icon": icon,
                "span": span,
                "bills": len(rows),
                "amount": amount,
                "share": amount / total,
            }
        )
    return bands


def spotlight(queue: pd.DataFrame, status: pd.DataFrame) -> dict[str, object] | None:
    """The #1 customer as a raw ledger entry and what KhataPulse reads from it."""
    due = queue[queue["priority"] > 0]
    if due.empty:
        return None
    top = due.iloc[0]
    bills = status[(status["customer"] == top["customer"]) & status["is_open"]]
    return {
        "customer": str(top["customer"]),
        "pending": float(top["outstanding"]),
        "age_days": int(top["max_age_days"]),
        "part_payments": int(bills["part_paid"].sum()),
        "open_bills": len(bills),
        "rank": int(top["rank"]),
        "window": str(top["msmed_status"]),
        "tone": str(top["tone"]),
        "next_action": str(top["next_action"]),
    }
