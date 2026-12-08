"""Shared helpers for building small ledgers in tests."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from src.ingest import IngestResult, ingest_ledger, read_csv_bytes
from src.ledger import allocate_payments, build_invoice_status

AS_OF = date(2026, 12, 8)
HEADER = "txn_type,invoice_id,customer,date,amount,txn_id,credit_days,disputed\n"


def ingest_text(body: str, as_of: date = AS_OF) -> IngestResult:
    """Ingest CSV text (header added automatically)."""
    return ingest_ledger(read_csv_bytes((HEADER + body).encode("utf-8")), as_of)


def status_from(body: str, as_of: date = AS_OF) -> pd.DataFrame:
    """Ingest + allocate + build invoice status in one step."""
    clean = ingest_text(body, as_of)
    return build_invoice_status(clean.invoices, allocate_payments(clean.invoices, clean.payments), as_of)


@pytest.fixture
def as_of() -> date:
    return AS_OF
