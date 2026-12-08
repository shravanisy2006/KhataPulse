"""Resilient ledger ingestion: read, normalise and validate a messy CSV.

Bad rows are never silently dropped and never crash the app: each one is moved
to a quarantine table with a plain-language reason the shop owner can fix.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from src import config


class LedgerSchemaError(ValueError):
    """Raised when the file as a whole cannot be used (empty, wrong columns...)."""


@dataclass(frozen=True)
class IngestResult:
    """Clean invoices, clean payments and the quarantined rows."""

    invoices: pd.DataFrame
    payments: pd.DataFrame
    rejected: pd.DataFrame


DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d.%m.%Y",
    "%Y/%m/%d",
    "%d-%b-%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%d-%m-%y",
    "%d/%m/%y",
    "%Y-%m-%d %H:%M:%S",
)

TXN_ALIASES = {
    "invoice": "invoice",
    "inv": "invoice",
    "bill": "invoice",
    "sale": "invoice",
    "payment": "payment",
    "pay": "payment",
    "paid": "payment",
    "receipt": "payment",
    "collection": "payment",
}
TRUE_VALUES = frozenset({"yes", "y", "true", "1", "disputed"})
FALSE_VALUES = frozenset({"no", "n", "false", "0", ""})
_CONTROL_CHARS = r"[\x00-\x1f\x7f]"


def read_csv_bytes(data: bytes) -> pd.DataFrame:
    """Decode uploaded bytes into an all-string DataFrame, enforcing size limits."""
    if not data:
        raise LedgerSchemaError("The file is empty.")
    if len(data) > config.MAX_UPLOAD_BYTES:
        limit_mb = config.MAX_UPLOAD_BYTES // (1024 * 1024)
        raise LedgerSchemaError(f"The file is larger than {limit_mb} MB.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise LedgerSchemaError(
            "The file is not UTF-8. In Excel choose 'Save As > CSV UTF-8'."
        ) from exc
    try:
        frame = pd.read_csv(
            io.StringIO(text), dtype=str, keep_default_na=False, skipinitialspace=True
        )
    except (pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
        raise LedgerSchemaError(f"Could not read the CSV: {exc}") from exc
    if len(frame) > config.MAX_ROWS:
        raise LedgerSchemaError(f"Too many rows (limit {config.MAX_ROWS:,}).")
    return frame


def normalise_columns(raw: pd.DataFrame) -> pd.DataFrame:
    """Map header spellings to the canonical schema and add missing optional columns."""
    frame = raw.copy()
    cleaned = [re.sub(r"[^a-z0-9]+", "_", str(c).strip().lower()).strip("_") for c in frame.columns]
    frame.columns = [config.COLUMN_ALIASES.get(c, c) for c in cleaned]
    frame = frame.loc[:, ~frame.columns.duplicated()]
    missing = [c for c in config.REQUIRED_COLUMNS if c not in frame.columns]
    if missing:
        raise LedgerSchemaError(
            f"Missing required column(s): {', '.join(missing)}. "
            f"Required: {', '.join(config.REQUIRED_COLUMNS)}."
        )
    for column in config.OPTIONAL_COLUMNS:
        if column not in frame.columns:
            frame[column] = ""
    columns = list(config.REQUIRED_COLUMNS + config.OPTIONAL_COLUMNS)
    return frame[columns].astype(str).apply(lambda s: s.str.strip())


def parse_amounts(values: pd.Series) -> pd.Series:
    """Parse '₹1,20,000.50', 'Rs. 500', '1200' into floats; anything else becomes NaN."""
    cleaned = (
        values.astype(str)
        .str.replace(r"(?i)(₹|inr|rs\.?)", "", regex=True)
        .str.replace(r"[,\s]", "", regex=True)
    )
    valid = cleaned.str.fullmatch(r"\d+(\.\d{1,2})?").fillna(False).astype(bool)
    return pd.to_numeric(cleaned.where(valid), errors="coerce").astype(float)


def parse_dates(values: pd.Series) -> pd.Series:
    """Parse mixed date formats, trying ISO first and then Indian day-first formats."""
    text = values.astype(str).str.strip()
    parsed = pd.Series(pd.NaT, index=text.index, dtype="datetime64[ns]")
    for fmt in DATE_FORMATS:
        pending = parsed.isna()
        if not pending.any():
            break
        attempt = pd.to_datetime(text[pending], format=fmt, errors="coerce")
        parsed.loc[pending] = attempt.astype("datetime64[ns]")
    return parsed.dt.normalize()


def _clean_text(values: pd.Series) -> pd.Series:
    """Remove control characters and collapse whitespace."""
    return (
        values.str.replace(_CONTROL_CHARS, "", regex=True)
        .str.replace(r"\s+", " ", regex=True)
        .str.strip()
    )


class _Reasons:
    """Collects the first rejection reason for each row."""

    def __init__(self, index: pd.Index) -> None:
        self.values = pd.Series("", index=index, dtype=object)

    def flag(self, mask: pd.Series, reason: str) -> None:
        target = mask.fillna(False).astype(bool) & (self.values == "")
        self.values.loc[target] = reason

    @property
    def ok(self) -> pd.Series:
        return self.values == ""


def ingest_ledger(raw: pd.DataFrame, as_of: date) -> IngestResult:
    """Validate a raw ledger and split it into invoices, payments and rejected rows."""
    frame = normalise_columns(raw)
    source_row = pd.Series(np.arange(len(frame)) + 2, index=frame.index)  # row 1 = header
    reasons = _Reasons(frame.index)

    txn = frame["txn_type"].str.lower().map(TXN_ALIASES)
    customer = _clean_text(frame["customer"])
    invoice_id = _clean_text(frame["invoice_id"]).str.upper()
    txn_id = _clean_text(frame["txn_id"]).str.upper()
    amount = parse_amounts(frame["amount"])
    when = parse_dates(frame["date"])
    is_invoice = txn == "invoice"

    reasons.flag(txn.isna(), "Unknown txn_type (use 'invoice' or 'payment')")
    reasons.flag(customer == "", "Customer name is missing")
    reasons.flag(customer.str.len() > config.MAX_CUSTOMER_NAME_LEN, "Customer name is too long")
    reasons.flag(is_invoice & (invoice_id == ""), "Invoice row has no invoice_id")
    reasons.flag(invoice_id.str.len() > config.MAX_ID_LEN, "invoice_id is too long")
    reasons.flag(amount.isna(), "Amount is not a valid positive number")
    reasons.flag(amount <= 0, "Amount must be greater than zero")
    reasons.flag(amount > config.MAX_AMOUNT, "Amount is unrealistically large")
    reasons.flag(when.isna(), "Date not recognised (use DD-MM-YYYY or YYYY-MM-DD)")
    reasons.flag(when > pd.Timestamp(as_of), "Date is in the future")
    reasons.flag(when < pd.Timestamp(config.MIN_VALID_DATE), "Date is before the year 2000")

    raw_days = frame["credit_days"]
    days = pd.to_numeric(raw_days.where(raw_days != ""), errors="coerce")
    bad_days = (raw_days != "") & (
        days.isna() | (days < 0) | (days > config.MAX_CREDIT_DAYS) | (days % 1 != 0)
    )
    reasons.flag(is_invoice & bad_days, "credit_days must be a whole number from 0 to 180")
    credit_days = days.where(~bad_days).fillna(config.DEFAULT_CREDIT_DAYS).astype(int)

    disputed_text = frame["disputed"].str.lower()
    known = disputed_text.isin(TRUE_VALUES | FALSE_VALUES)
    reasons.flag(~known, "disputed must be yes or no")
    disputed = disputed_text.isin(TRUE_VALUES)

    # Duplicate invoice ids among otherwise-valid invoices: keep the first one.
    valid_invoice = reasons.ok & is_invoice
    duplicate = pd.Series(False, index=frame.index)
    duplicate.loc[valid_invoice] = invoice_id[valid_invoice].duplicated(keep="first")
    reasons.flag(duplicate, "Duplicate invoice_id (first occurrence kept)")

    # Payments that repeat a non-empty reference are double entries.
    valid_payment = reasons.ok & (txn == "payment")
    has_ref = valid_payment & (txn_id != "")
    repeat_ref = pd.Series(False, index=frame.index)
    repeat_ref.loc[has_ref] = txn_id[has_ref].duplicated(keep="first")
    reasons.flag(repeat_ref, "Duplicate payment reference (txn_id)")

    # Cross-check payments that name an invoice.
    valid_invoice = reasons.ok & is_invoice
    keys = invoice_id[valid_invoice]
    customer_of = dict(zip(keys, customer[valid_invoice].str.casefold(), strict=True))
    date_of = dict(zip(keys, when[valid_invoice], strict=True))
    linked = reasons.ok & (txn == "payment") & (invoice_id != "")
    target_customer = invoice_id.map(customer_of)
    target_date = pd.to_datetime(invoice_id.map(date_of))
    reasons.flag(linked & target_customer.isna(), "Payment refers to an unknown invoice_id")
    reasons.flag(
        linked & (target_customer != customer.str.casefold()),
        "Payment customer does not match the invoice's customer",
    )
    reasons.flag(linked & (when < target_date), "Payment is dated before its invoice")

    # Use one display name per customer (first spelling seen, case-insensitive).
    key = customer.str.casefold()
    display_name = customer.groupby(key).transform("first")

    ok = reasons.ok
    invoices = pd.DataFrame(
        {
            "invoice_id": invoice_id,
            "customer": display_name,
            "invoice_date": when,
            "amount": amount.round(2),
            "credit_days": credit_days,
            "disputed": disputed,
            "source_row": source_row,
        }
    )[ok & is_invoice].reset_index(drop=True)

    payments = pd.DataFrame(
        {
            "txn_id": txn_id,
            "invoice_id": invoice_id,
            "customer": display_name,
            "payment_date": when,
            "amount": amount.round(2),
            "source_row": source_row,
        }
    )[ok & (txn == "payment")].reset_index(drop=True)

    rejected = frame[~ok].copy()
    rejected.insert(0, "reason", reasons.values[~ok])
    rejected.insert(0, "source_row", source_row[~ok])
    return IngestResult(invoices=invoices, payments=payments, rejected=rejected.reset_index(drop=True))
