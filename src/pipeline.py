"""End-to-end processing: raw CSV bytes -> every table the dashboard needs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd

from src.cashflow import forecast_inflows
from src.ingest import ingest_ledger, read_csv_bytes
from src.insights import todays_plan
from src.ledger import allocate_payments, build_invoice_status
from src.scoring import build_call_queue, reliability_scores


@dataclass(frozen=True)
class LedgerAnalysis:
    """All derived tables for one ledger snapshot."""

    status: pd.DataFrame
    reliability: pd.DataFrame
    queue: pd.DataFrame
    forecast: pd.DataFrame
    rejected: pd.DataFrame
    notes: list[str]
    advances: pd.Series
    total_rows: int
    plan: list[str]


def analyse_ledger(data: bytes, as_of: date, msme_registered: bool) -> LedgerAnalysis:
    """Run ingestion, matching, ageing, scoring and forecasting.

    Raises LedgerSchemaError when the file cannot be used at all, or ValueError
    when no valid invoices remain after validation.
    """
    raw = read_csv_bytes(data)
    clean = ingest_ledger(raw, as_of)
    if clean.invoices.empty:
        raise ValueError("No valid invoice rows found. See the rejected-rows report for reasons.")
    allocation = allocate_payments(clean.invoices, clean.payments)
    status = build_invoice_status(clean.invoices, allocation, as_of)
    reliability = reliability_scores(status)
    queue = build_call_queue(status, reliability, allocation.advances, msme_registered)
    queue["phone"] = queue["customer"].map(clean.contacts).fillna("")
    forecast = forecast_inflows(status, reliability, as_of)
    return LedgerAnalysis(
        status=status,
        reliability=reliability,
        queue=queue,
        forecast=forecast,
        rejected=clean.rejected,
        notes=allocation.notes,
        advances=allocation.advances,
        total_rows=len(raw),
        plan=todays_plan(queue, status),
    )
