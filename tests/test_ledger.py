"""Payment matching, ageing and 45-day window tests."""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from src.ledger import age_bucket, allocate_payments, msmed_status
from tests.conftest import AS_OF, ingest_text, status_from


def _d(days_ago: int) -> str:
    return (AS_OF - timedelta(days=days_ago)).isoformat()


def test_partial_payment_leaves_balance() -> None:
    status = status_from(
        f"invoice,INV-1,A,{_d(40)},10000,,30,no\npayment,INV-1,A,{_d(20)},4000,P1,,\n"
    ).set_index("invoice_id")
    assert status.loc["INV-1", "balance"] == 6000
    assert status.loc["INV-1", "part_paid"]
    assert status.loc["INV-1", "days_overdue"] == 10


def test_unlinked_payment_goes_to_oldest_invoice_first() -> None:
    status = status_from(
        f"invoice,INV-NEW,A,{_d(10)},1000,,30,no\n"
        f"invoice,INV-OLD,A,{_d(50)},1000,,30,no\n"
        f"payment,,A,{_d(5)},1500,P1,,\n"
    ).set_index("invoice_id")
    assert status.loc["INV-OLD", "balance"] == 0
    assert status.loc["INV-NEW", "balance"] == 500


def test_overpayment_spills_over_and_is_noted() -> None:
    clean = ingest_text(
        f"invoice,INV-1,A,{_d(60)},1000,,30,no\n"
        f"invoice,INV-2,A,{_d(50)},1000,,30,no\n"
        f"payment,INV-2,A,{_d(5)},1500,P1,,\n"
    )
    result = allocate_payments(clean.invoices, clean.payments)
    applied = result.allocations.groupby("invoice_id")["applied"].sum()
    assert applied["INV-2"] == 1000 and applied["INV-1"] == 500
    assert any("Over-payment" in n for n in result.notes)


def test_leftover_credit_becomes_advance() -> None:
    clean = ingest_text(f"invoice,INV-1,A,{_d(30)},1000,,30,no\npayment,INV-1,A,{_d(5)},1800,P1,,\n")
    result = allocate_payments(clean.invoices, clean.payments)
    assert result.advances["A"] == 800


def test_advance_is_adjusted_against_later_invoice() -> None:
    status = status_from(
        f"invoice,INV-1,A,{_d(40)},1000,,30,no\n"
        f"payment,INV-1,A,{_d(30)},1500,P1,,\n"
        f"invoice,INV-2,A,{_d(10)},1000,,30,no\n"
    ).set_index("invoice_id")
    assert status.loc["INV-2", "balance"] == 500


def test_settled_invoice_lateness() -> None:
    status = status_from(
        f"invoice,INV-1,A,{_d(60)},1000,,30,no\npayment,INV-1,A,{_d(20)},1000,P1,,\n"
    ).set_index("invoice_id")
    assert not status.loc["INV-1", "is_open"]
    assert status.loc["INV-1", "days_late"] == 10
    assert status.loc["INV-1", "bucket"] == "Settled"


@pytest.mark.parametrize(
    ("age", "bucket"),
    [(0, "0-30"), (30, "0-30"), (31, "31-45"), (45, "31-45"), (46, "46-90"), (90, "46-90"), (91, "90+")],
)
def test_age_bucket_boundaries(age: int, bucket: str) -> None:
    assert age_bucket(pd.Series([age])).iloc[0] == bucket


@pytest.mark.parametrize(
    ("age", "label"),
    [(37, "Within"), (38, "Approaching"), (45, "Approaching"), (46, "Breached")],
)
def test_msmed_window_boundaries(age: int, label: str) -> None:
    assert msmed_status(pd.Series([age]), pd.Series([True])).iloc[0] == label


def test_paid_invoice_is_settled_in_window() -> None:
    assert msmed_status(pd.Series([100]), pd.Series([False])).iloc[0] == "Settled"


def test_as_of_date_changes_ageing() -> None:
    body = "invoice,INV-1,A,2026-11-01,1000,,30,no\n"
    early = status_from(body, date(2026, 11, 20)).iloc[0]
    late = status_from(body, date(2026, 12, 20)).iloc[0]
    assert early["msmed_status"] == "Within" and late["msmed_status"] == "Breached"
