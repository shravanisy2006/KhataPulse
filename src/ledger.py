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


class _CustomerBook:
    """Open balances for one customer and the rules for applying money to them."""

    def __init__(self, invoices: pd.DataFrame, records: list[tuple[str, pd.Timestamp, float]]) -> None:
        self.balance = dict(zip(invoices["invoice_id"], invoices["amount"].astype(float), strict=True))
        self.issued = dict(zip(invoices["invoice_id"], invoices["invoice_date"], strict=True))
        self.order = _open_order(invoices)
        self.records = records

    def apply(self, inv_id: str, amount: float, when: pd.Timestamp) -> float:
        """Apply up to `amount` to one invoice; return what is left over."""
        used = min(amount, self.balance[inv_id])
        if used <= _EPSILON:
            return amount
        self.balance[inv_id] = round(self.balance[inv_id] - used, 2)
        self.records.append((inv_id, when, round(used, 2)))
        return round(amount - used, 2)

    def apply_fifo(self, amount: float, when: pd.Timestamp, issued_by: pd.Timestamp | None) -> float:
        """Apply to oldest-due open invoices (optionally only those issued by a date)."""
        for inv_id in self.order:
            if amount <= _EPSILON:
                break
            if issued_by is None or self.issued[inv_id] <= issued_by:
                apply_on = when if issued_by is not None else self.issued[inv_id]
                amount = self.apply(inv_id, amount, apply_on)
        return amount

    def apply_payment(self, pay: tuple, customer: str, notes: list[str]) -> float:
        """Rules 1-2 for one payment; returns any unapplied remainder."""
        remaining = float(pay.amount)
        if pay.invoice_id:
            remaining = self.apply(pay.invoice_id, remaining, pay.payment_date)
            if remaining > _EPSILON:
                notes.append(
                    f"Over-payment of ₹{remaining:,.2f} on {pay.invoice_id} ({customer}) "
                    "moved to the oldest open invoices."
                )
        return self.apply_fifo(remaining, pay.payment_date, issued_by=pay.payment_date)


def _allocate_customer(
    customer: str,
    invoices: pd.DataFrame,
    payments: pd.DataFrame,
    records: list[tuple[str, pd.Timestamp, float]],
    notes: list[str],
) -> float:
    """Allocate one customer's payments; return the unapplied advance."""
    book = _CustomerBook(invoices, records)
    credit = 0.0
    # Sequential by nature: each payment changes the balances the next one sees.
    for pay in payments.sort_values(["payment_date", "source_row"]).itertuples(index=False):
        credit += max(book.apply_payment(pay, customer, notes), 0.0)
    # Rule 3: leftover credit is adjusted against later invoices on their issue date.
    return book.apply_fifo(credit, pd.NaT, issued_by=None)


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
        cust_pay = payments[payments["customer"] == customer]
        credit = _allocate_customer(str(customer), cust_inv, cust_pay, records, notes)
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
    return pd.cut(age_days, bins=list(config.AGE_BUCKET_EDGES), labels=list(config.AGE_BUCKETS)).astype(
        object
    )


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


def build_invoice_status(invoices: pd.DataFrame, allocation: AllocationResult, as_of: date) -> pd.DataFrame:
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
    status["lifecycle"] = lifecycle_stage(status)
    return status


LIFECYCLE_STAGES = ("Settled", "Disputed — on hold", "MSMED breach", "Overdue", "Part-paid", "Not yet due")


def lifecycle_stage(status: pd.DataFrame) -> pd.Series:
    """Follow-up stage of each bill, from first match: settled → disputed → breach → overdue …"""
    stage = np.select(
        [
            ~status["is_open"],
            status["disputed"],
            status["age_days"] > config.MSMED_LIMIT_DAYS,
            status["days_overdue"] > 0,
            status["paid"] > 0,
        ],
        list(LIFECYCLE_STAGES[:-1]),
        default=LIFECYCLE_STAGES[-1],
    )
    return pd.Series(stage, index=status.index)
