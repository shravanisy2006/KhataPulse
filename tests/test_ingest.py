"""Ingestion and validation tests."""

from __future__ import annotations

import pandas as pd
import pytest

from src import config
from src.ingest import LedgerSchemaError, ingest_ledger, parse_amounts, parse_dates, read_csv_bytes
from tests.conftest import ingest_text


def test_parse_amounts_handles_rupee_symbols_and_commas() -> None:
    values = pd.Series(["₹1,20,000", "Rs. 500", "INR 2,500.50", "1200", "abc", "-50", ""])
    parsed = parse_amounts(values)
    assert parsed.iloc[:4].tolist() == [120000.0, 500.0, 2500.5, 1200.0]
    assert parsed.iloc[4:].isna().all()


def test_parse_dates_mixed_formats_day_first() -> None:
    values = pd.Series(["2026-11-03", "03-11-2026", "03/11/2026", "03 Nov 2026", "31/02/2026"])
    parsed = parse_dates(values)
    assert (parsed.iloc[:4] == pd.Timestamp("2026-11-03")).all()
    assert pd.isna(parsed.iloc[4])


def test_valid_rows_are_split_into_invoices_and_payments() -> None:
    result = ingest_text(
        'invoice,inv-1,Ravi Stores,01-11-2026,"₹10,000",,30,no\n'
        "Receipt,INV-1,ravi stores,15/11/2026,4000,UPI1,,\n"
    )
    assert len(result.invoices) == 1 and len(result.payments) == 1
    assert result.invoices.loc[0, "invoice_id"] == "INV-1"
    assert result.payments.loc[0, "customer"] == "Ravi Stores"  # case-insensitive match
    assert result.rejected.empty


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        ("refund,INV-1,A,2026-11-01,100,,,", "Unknown txn_type"),
        ("invoice,INV-1,,2026-11-01,100,,,", "Customer name is missing"),
        ("invoice,,A,2026-11-01,100,,,", "no invoice_id"),
        ("invoice,INV-1,A,2026-11-01,abc,,,", "not a valid positive number"),
        ("invoice,INV-1,A,2026-11-01,0,,,", "greater than zero"),
        ("invoice,INV-1,A,2027-01-01,100,,,", "future"),
        ("invoice,INV-1,A,1999-01-01,100,,,", "before the year 2000"),
        ("invoice,INV-1,A,not-a-date,100,,,", "Date not recognised"),
        ("invoice,INV-1,A,2026-11-01,100,,500,", "credit_days"),
        ("invoice,INV-1,A,2026-11-01,100,,,maybe", "disputed"),
        ("payment,INV-404,A,2026-11-01,100,P1,,", "unknown invoice_id"),
    ],
)
def test_bad_rows_are_quarantined_with_reason(row: str, reason: str) -> None:
    result = ingest_text(row + "\n")
    assert len(result.rejected) == 1
    assert reason in result.rejected.loc[0, "reason"]
    assert result.rejected.loc[0, "source_row"] == 2


def test_duplicate_invoice_keeps_first() -> None:
    result = ingest_text("invoice,INV-1,A,2026-11-01,100,,,\ninvoice,INV-1,A,2026-11-02,999,,,\n")
    assert result.invoices["amount"].tolist() == [100.0]
    assert "Duplicate invoice_id" in result.rejected.loc[0, "reason"]


def test_duplicate_payment_reference_rejected() -> None:
    result = ingest_text(
        "invoice,INV-1,A,2026-11-01,1000,,,\n"
        "payment,INV-1,A,2026-11-05,100,UPI1,,\npayment,INV-1,A,2026-11-05,100,UPI1,,\n"
    )
    assert len(result.payments) == 1
    assert "Duplicate payment reference" in result.rejected.loc[0, "reason"]


def test_payment_customer_mismatch_and_date_before_invoice() -> None:
    result = ingest_text(
        "invoice,INV-1,A,2026-11-10,1000,,,\n"
        "payment,INV-1,B,2026-11-12,100,P1,,\n"
        "payment,INV-1,A,2026-11-01,100,P2,,\n"
    )
    reasons = result.rejected["reason"].tolist()
    assert any("does not match" in r for r in reasons)
    assert any("before its invoice" in r for r in reasons)


def test_column_aliases_and_missing_optional_columns() -> None:
    data = b"Type,Bill No,Party,Date,Amt\ninvoice,B1,Asha,2026-11-01,500\n"
    result = ingest_ledger(read_csv_bytes(data), pd.Timestamp("2026-12-08").date())
    assert result.invoices.loc[0, "credit_days"] == config.DEFAULT_CREDIT_DAYS
    assert not result.invoices.loc[0, "disputed"]
    assert result.contacts.empty  # no phone column is fine

    # Optional phone column ("Mobile" alias): +91/0 prefixes and separators are normalised.
    data = (
        b"Type,Bill No,Party,Date,Amt,Mobile\n"
        b"invoice,B1,Asha,2026-11-01,500,+91 98765-43210\n"
        b"invoice,B2,Ravi,2026-11-01,500,09876501234\n"
        b"invoice,B3,Mira,2026-11-01,500,12345\n"
    )
    result = ingest_ledger(read_csv_bytes(data), pd.Timestamp("2026-12-08").date())
    assert result.contacts.to_dict() == {"Asha": "9876543210", "Ravi": "9876501234"}
    assert result.rejected.loc[0, "reason"] == "phone must be a 10-digit Indian mobile number"


def test_missing_required_column_raises() -> None:
    with pytest.raises(LedgerSchemaError, match="Missing required column"):
        ingest_ledger(read_csv_bytes(b"customer,amount\nA,100\n"), pd.Timestamp("2026-12-08").date())


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"", "empty"),
        (b"\xff\xfe\x00bad", "UTF-8"),
        (b"a" * (config.MAX_UPLOAD_BYTES + 1), "larger"),
    ],
    ids=["empty-file", "not-utf8", "too-large"],  # short ids: Windows env-var limit
)
def test_unusable_files_raise_friendly_errors(data: bytes, message: str) -> None:
    with pytest.raises(LedgerSchemaError, match=message):
        read_csv_bytes(data)
