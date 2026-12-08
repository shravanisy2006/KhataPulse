"""Payment matching, invoice balances, ageing buckets and the 45-day MSMED window."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from src import config

_EPSILON = 0.005  # half a paisa: treat smaller balances as settled


@dataclass
class AllocationResult:
    """How every rupee received was applied, plus leftover advances and notes."""

    allocations: pd.DataFrame
    advances: pd.Series  # unapplied credit per customer
    notes: list[str] = field(default_factory=list)


def _open_order(invoices: pd.DataFrame) -> list[str]:
    """Oldest-due-first order used for FIFO allocation."""
    ordered = invoices.assign(
        due=invoices["invoice_date"] + pd.to_timedelta(invoices["credit_days"], unit="D")
    ).sort_values(["due", "invoice_date", "invoice_id"])
    return ordered["invoice_id"].tolist()


def _apply(
    balance: dict[str, float],
    records: list[tuple[str, pd.Timestamp, float]],
    inv_id: str,
    amount: float,
    when: pd.Timestamp,
) -> float:
    """Apply up to `amount` to one invoice; return what is left over."""
    used = min(amount, balance[inv_id])
    if used <= _EPSILON:
        return amount
    balance[inv_id] = round(balance[inv_id] - used, 2)
    records.append((inv_id, when, round(used, 2)))
    return round(amount - used, 2)


def allocate_payments(invoices: pd.DataFrame, payments: pd.DataFrame) -> AllocationResult:
    """Apply payments to invoices.

    Rules, per customer, in date order:
      1. A payment that names an invoice is applied to that invoice first.
      2. Any excess (over-payment) or an un-linked payment is applied FIFO to the
         customer's oldest-due open invoices dated on or before the payment.
      3. Credit still left at the end is adjusted against later invoices (FIFO,
         on the invoice date); anything remaining is an unapplied advance.
    """
    records: list[tuple[str, pd.Timestamp, float]] = []
    notes: list[str] = []
    advances: dict[str, float] = {}

    for customer, cust_inv in invoices.groupby("customer", sort=False):
        balance = dict(zip(cust_inv["invoice_id"], cust_inv["amount"].astype(float), strict=True))
        issued = dict(zip(cust_inv["invoice_id"], cust_inv["invoice_date"], strict=True))
        order = _open_order(cust_inv)
        cust_pay = payments[payments["customer"] == customer].sort_values(
            ["payment_date", "source_row"]
        )
        credit = 0.0

        for pay in cust_pay.itertuples(index=False):
            remaining = float(pay.amount)
            if pay.invoice_id:
                remaining = _apply(balance, records, pay.invoice_id, remaining, pay.payment_date)
                if remaining > _EPSILON:
                    notes.append(
                        f"Over-payment of ₹{remaining:,.2f} on {pay.invoice_id} ({customer}) "
                        "moved to the oldest open invoices."
                    )
            for inv_id in order:
                if remaining <= _EPSILON:
                    break
                if balance[inv_id] > _EPSILON and issued[inv_id] <= pay.payment_date:
                    remaining = _apply(balance, records, inv_id, remaining, pay.payment_date)
            credit += max(remaining, 0.0)

        for inv_id in order:  # adjust advances against later invoices
            if credit <= _EPSILON:
                break
            if balance[inv_id] > _EPSILON:
                credit = _apply(balance, records, inv_id, credit, issued[inv_id])
        if credit > _EPSILON:
            advances[str(customer)] = round(credit, 2)
            notes.append(f"{customer} has an unapplied advance of ₹{credit:,.2f}.")

    # Payments from customers with no invoices at all are pure advances.
    orphan = payments[~payments["customer"].isin(invoices["customer"])]
    for customer, total in orphan.groupby("customer")["amount"].sum().items():
        advances[str(customer)] = round(advances.get(str(customer), 0.0) + float(total), 2)
        notes.append(f"{customer} paid ₹{total:,.2f} but has no invoices (advance).")

    allocations = pd.DataFrame(records, columns=["invoice_id", "applied_date", "applied"])
    return AllocationResult(allocations, pd.Series(advances, dtype=float), notes)


def age_bucket(age_days: pd.Series) -> pd.Series:
    """Map days-since-invoice to the 0-30 / 31-45 / 46-90 / 90+ buckets."""
    return pd.cut(
        age_days, bins=list(config.AGE_BUCKET_EDGES), labels=list(config.AGE_BUCKETS)
    ).astype(object)


def msmed_status(age_days: pd.Series, is_open: pd.Series) -> pd.Series:
    """Label each invoice against the 45-day MSMED window."""
    return pd.Series(
        np.select(
            [~is_open, age_days > config.MSMED_LIMIT_DAYS, age_days >= config.MSMED_WARNING_START_DAY],
            ["Settled", "Breached", "Approaching"],
            default="Within",
        ),
        index=age_days.index,
    )


def build_invoice_status(
    invoices: pd.DataFrame, allocation: AllocationResult, as_of: date
) -> pd.DataFrame:
    """One row per invoice with balance, due date, ageing and lateness facts."""
    today = pd.Timestamp(as_of)
    alloc = allocation.allocations
    paid = alloc.groupby("invoice_id")["applied"].sum()
    count = alloc.groupby("invoice_id")["applied"].size()
    last = alloc.groupby("invoice_id")["applied_date"].max()

    status = invoices.copy()
    status["paid"] = status["invoice_id"].map(paid).fillna(0.0).round(2)
    status["balance"] = (status["amount"] - status["paid"]).clip(lower=0).round(2)
    status["payment_count"] = status["invoice_id"].map(count).fillna(0).astype(int)
    status["due_date"] = status["invoice_date"] + pd.to_timedelta(status["credit_days"], unit="D")
    is_open = status["balance"] > _EPSILON
    status["is_open"] = is_open
    status["settled_date"] = pd.to_datetime(status["invoice_id"].map(last)).where(~is_open)
    status["age_days"] = (today - status["invoice_date"]).dt.days
    status["days_overdue"] = (today - status["due_date"]).dt.days
    status["days_late"] = np.where(
        is_open,
        status["days_overdue"].clip(lower=0),
        (status["settled_date"] - status["due_date"]).dt.days.clip(lower=0),
    )
    status["bucket"] = age_bucket(status["age_days"]).where(is_open, "Settled")
    status["msmed_status"] = msmed_status(status["age_days"], is_open)
    status["msmed_days_left"] = config.MSMED_LIMIT_DAYS - status["age_days"]
    status["part_paid"] = (status["payment_count"] > 1) | (is_open & (status["paid"] > 0))
    return status
