"""Resilient ledger ingestion: read, normalise and validate a messy CSV.

Bad rows are never silently dropped and never crash the app: each one is moved
to a quarantine table with a plain-language reason the shop owner can fix.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

from src import config


class LedgerSchemaError(ValueError):
    """Raised when the file as a whole cannot be used (empty, wrong columns...)."""


@dataclass(frozen=True)
class IngestResult:
    """Clean invoices, clean payments, the quarantined rows and customer phone numbers."""

    invoices: pd.DataFrame
    payments: pd.DataFrame
    rejected: pd.DataFrame
    contacts: pd.Series = field(default_factory=lambda: pd.Series(dtype=str))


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
        raise LedgerSchemaError("The file is not UTF-8. In Excel choose 'Save As > CSV UTF-8'.") from exc
    try:
        frame = pd.read_csv(io.StringIO(text), dtype=str, keep_default_na=False, skipinitialspace=True)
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
    return values.str.replace(_CONTROL_CHARS, "", regex=True).str.replace(r"\s+", " ", regex=True).str.strip()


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


def _parse_fields(frame: pd.DataFrame) -> pd.DataFrame:
    """Typed, cleaned view of the raw columns (one row per input row)."""
    customer = _clean_text(frame["customer"])
    return pd.DataFrame(
        {
            "txn": frame["txn_type"].str.lower().map(TXN_ALIASES),
            "customer": customer,
            "customer_key": customer.str.casefold(),
            "invoice_id": _clean_text(frame["invoice_id"]).str.upper(),
            "txn_id": _clean_text(frame["txn_id"]).str.upper(),
            "amount": parse_amounts(frame["amount"]),
            "when": parse_dates(frame["date"]),
            "source_row": np.arange(len(frame)) + 2,  # row 1 is the header
        },
        index=frame.index,
    )


def _check_basic_fields(f: pd.DataFrame, reasons: _Reasons, as_of: date) -> None:
    """Row-level checks that need no other rows."""
    is_invoice = f["txn"] == "invoice"
    reasons.flag(f["txn"].isna(), "Unknown txn_type (use 'invoice' or 'payment')")
    reasons.flag(f["customer"] == "", "Customer name is missing")
    reasons.flag(f["customer"].str.len() > config.MAX_CUSTOMER_NAME_LEN, "Customer name is too long")
    reasons.flag(is_invoice & (f["invoice_id"] == ""), "Invoice row has no invoice_id")
    reasons.flag(f["invoice_id"].str.len() > config.MAX_ID_LEN, "invoice_id is too long")
    reasons.flag(f["amount"].isna(), "Amount is not a valid positive number")
    reasons.flag(f["amount"] <= 0, "Amount must be greater than zero")
    reasons.flag(f["amount"] > config.MAX_AMOUNT, "Amount is unrealistically large")
    reasons.flag(f["when"].isna(), "Date not recognised (use DD-MM-YYYY or YYYY-MM-DD)")
    reasons.flag(f["when"] > pd.Timestamp(as_of), "Date is in the future")
    reasons.flag(f["when"] < pd.Timestamp(config.MIN_VALID_DATE), "Date is before the year 2000")


def _parse_credit_days(raw: pd.Series, is_invoice: pd.Series, reasons: _Reasons) -> pd.Series:
    """Whole days 0-180; blank means the default credit period."""
    days = pd.to_numeric(raw.where(raw != ""), errors="coerce")
    bad = (raw != "") & (days.isna() | (days < 0) | (days > config.MAX_CREDIT_DAYS) | (days % 1 != 0))
    reasons.flag(is_invoice & bad, "credit_days must be a whole number from 0 to 180")
    return days.where(~bad).fillna(config.DEFAULT_CREDIT_DAYS).astype(int)


def _parse_disputed(raw: pd.Series, reasons: _Reasons) -> pd.Series:
    """yes/no style flag; anything else is rejected."""
    text = raw.str.lower()
    reasons.flag(~text.isin(TRUE_VALUES | FALSE_VALUES), "disputed must be yes or no")
    return text.isin(TRUE_VALUES)


def parse_phones(raw: pd.Series) -> pd.Series:
    """Normalise Indian mobile numbers to 10 digits; '' if blank, NaN if invalid."""
    digits = raw.astype(str).str.replace(r"\D", "", regex=True)
    digits = digits.str.replace(r"^(91|0)(?=\d{10}$)", "", regex=True)
    valid = digits.str.fullmatch(r"[6-9]\d{9}").fillna(False).astype(bool)
    return digits.where(valid | (digits == ""))


def _parse_phone(raw: pd.Series, reasons: _Reasons) -> pd.Series:
    """Optional WhatsApp number; an invalid one is rejected so it can be fixed."""
    phones = parse_phones(raw)
    reasons.flag(phones.isna(), "phone must be a 10-digit Indian mobile number")
    return phones.fillna("")


def _first_seen_duplicates(values: pd.Series, mask: pd.Series) -> pd.Series:
    """True for repeats of a value among the masked rows (first occurrence kept)."""
    repeats = pd.Series(False, index=values.index)
    repeats.loc[mask] = values[mask].duplicated(keep="first")
    return repeats


def _check_duplicates(f: pd.DataFrame, reasons: _Reasons) -> None:
    """Duplicate invoice ids and repeated payment references."""
    valid_invoice = reasons.ok & (f["txn"] == "invoice")
    reasons.flag(
        _first_seen_duplicates(f["invoice_id"], valid_invoice),
        "Duplicate invoice_id (first occurrence kept)",
    )
    has_ref = reasons.ok & (f["txn"] == "payment") & (f["txn_id"] != "")
    reasons.flag(_first_seen_duplicates(f["txn_id"], has_ref), "Duplicate payment reference (txn_id)")


def _check_payment_links(f: pd.DataFrame, reasons: _Reasons) -> None:
    """A payment that names an invoice must match that invoice's customer and date."""
    valid_invoice = reasons.ok & (f["txn"] == "invoice")
    invoices = f[valid_invoice]
    # Plain dicts (not Series) so an empty invoice set still maps cleanly to NaN/NaT.
    customer_of = dict(zip(invoices["invoice_id"], invoices["customer_key"], strict=True))
    date_of = dict(zip(invoices["invoice_id"], invoices["when"], strict=True))
    target_customer = f["invoice_id"].map(customer_of)
    target_date = pd.to_datetime(f["invoice_id"].map(date_of))
    linked = reasons.ok & (f["txn"] == "payment") & (f["invoice_id"] != "")
    reasons.flag(linked & target_customer.isna(), "Payment refers to an unknown invoice_id")
    reasons.flag(
        linked & (target_customer != f["customer_key"]),
        "Payment customer does not match the invoice's customer",
    )
    reasons.flag(linked & (f["when"] < target_date), "Payment is dated before its invoice")


def _build_result(frame: pd.DataFrame, f: pd.DataFrame, reasons: _Reasons) -> IngestResult:
    """Split validated rows into invoices, payments and the quarantine table."""
    ok = reasons.ok
    f = f.assign(
        customer=f["customer"].groupby(f["customer_key"]).transform("first"),  # one spelling
        amount=f["amount"].round(2),
    )
    invoices = f[ok & (f["txn"] == "invoice")].rename(columns={"when": "invoice_date"})
    payments = f[ok & (f["txn"] == "payment")].rename(columns={"when": "payment_date"})
    rejected = frame[~ok].copy()
    rejected.insert(0, "reason", reasons.values[~ok])
    rejected.insert(0, "source_row", f["source_row"][~ok])
    with_phone = f[ok & (f["phone"] != "")]
    contacts = with_phone.groupby("customer", sort=False)["phone"].first()
    return IngestResult(
        invoices=invoices[
            ["invoice_id", "customer", "invoice_date", "amount", "credit_days", "disputed", "source_row"]
        ].reset_index(drop=True),
        payments=payments[
            ["txn_id", "invoice_id", "customer", "payment_date", "amount", "source_row"]
        ].reset_index(drop=True),
        rejected=rejected.reset_index(drop=True),
        contacts=contacts,
    )


def ingest_ledger(raw: pd.DataFrame, as_of: date) -> IngestResult:
    """Validate a raw ledger and split it into invoices, payments and rejected rows.

    Each row keeps the FIRST reason it fails, so the owner sees one clear fix per row.
    """
    frame = normalise_columns(raw)
    fields = _parse_fields(frame)
    reasons = _Reasons(frame.index)
    _check_basic_fields(fields, reasons, as_of)
    is_invoice = fields["txn"] == "invoice"
    fields["credit_days"] = _parse_credit_days(frame["credit_days"], is_invoice, reasons)
    fields["disputed"] = _parse_disputed(frame["disputed"], reasons)
    fields["phone"] = _parse_phone(frame["phone"], reasons)
    _check_duplicates(fields, reasons)
    _check_payment_links(fields, reasons)
    return _build_result(frame, fields, reasons)
