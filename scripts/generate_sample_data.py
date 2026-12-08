"""Generate data/sample_ledger.csv — a realistic, deliberately messy credit ledger.

Run from the project root:  python scripts/generate_sample_data.py
Output is deterministic (fixed seed) and dated relative to SAMPLE_REFERENCE_DATE.
All business names are fictional.
"""

from __future__ import annotations

import csv
import random
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.config import SAMPLE_REFERENCE_DATE  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "data" / "sample_ledger.csv"
FIELDS = ["txn_type", "invoice_id", "customer", "date", "amount", "txn_id", "credit_days", "disputed"]

# name, invoices, typical bill (₹), mean days late, part-pay chance, dispute chance
PROFILES = [
    ("Shree Ganesh Traders", 10, 18000, -2, 0.05, 0.0),
    ("Patil Hardware Stores", 9, 26000, 4, 0.10, 0.0),
    ("Sai Krupa Kirana", 12, 6500, 1, 0.15, 0.0),
    ("Om Sai Electricals", 8, 42000, 22, 0.35, 0.10),
    ("Mahalaxmi Textiles", 7, 55000, 40, 0.40, 0.15),
    ("Deshmukh Auto Parts", 9, 31000, 12, 0.20, 0.0),
    ("Jai Bhavani Caterers", 6, 14000, 55, 0.50, 0.0),
    ("Kulkarni Medicals", 10, 9500, 0, 0.05, 0.0),
    ("Royal Bakers", 8, 7800, 8, 0.25, 0.0),
    ("Shivam Constructions", 5, 120000, 65, 0.45, 0.20),
    ("Pune Fresh Mart", 11, 12000, 3, 0.10, 0.0),
    ("Annapurna Mess", 6, 5200, 30, 0.30, 0.0),
    ("Vighnaharta Packaging", 7, 38000, 18, 0.20, 0.10),
    ("Green Leaf Restaurant", 4, 16000, 6, 0.0, 0.0),
]
DATE_STYLES = ["%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d %b %Y"]


class LedgerGenerator:
    """Deterministic fake ledger. Random calls happen in a fixed order, so the same
    seed and date always produce byte-identical output."""

    def __init__(self, today: date, seed: int = 42) -> None:
        self.today = today
        self.rng = random.Random(seed)
        self.pay_ref = 1000
        self.inv_no = 1

    def fmt_date(self, day: date) -> str:
        return day.strftime(self.rng.choice(DATE_STYLES))

    def fmt_amount(self, value: float) -> str:
        style = self.rng.random()
        if style < 0.25:
            return f"₹{value:,.0f}"
        if style < 0.35:
            return f"Rs. {value:,.0f}"
        return f"{value:.0f}"

    def invoice(self, name: str, typical: float, disp_p: float) -> tuple[dict[str, str], dict]:
        """One invoice row plus the facts needed to generate its payments."""
        issued = self.today - timedelta(days=self.rng.randint(3, 170))
        amount = round(typical * self.rng.uniform(0.6, 1.4), -1)
        credit_days = self.rng.choice([15, 30, 30, 45])
        disputed = self.rng.random() < disp_p
        invoice_id = f"INV-{self.inv_no:04d}"
        self.inv_no += 1
        row = {
            "txn_type": "invoice",
            "invoice_id": invoice_id,
            "customer": name,
            "date": self.fmt_date(issued),
            "amount": self.fmt_amount(amount),
            "txn_id": "",
            "credit_days": str(credit_days),
            "disputed": "yes" if disputed else "no",
        }
        facts = {
            "id": invoice_id,
            "issued": issued,
            "amount": amount,
            "credit_days": credit_days,
            "disputed": disputed,
        }
        return row, facts

    def payment_parts(self, amount: float, part_p: float) -> list[float]:
        """Whole amount, or two instalments for a part-payer."""
        if self.rng.random() < part_p:
            first = round(amount * self.rng.uniform(0.3, 0.7), -1)
            return [first, amount - first]
        return [amount]

    def payments(self, name: str, inv: dict, late_mean: float, part_p: float) -> list[dict[str, str]]:
        """Payments received so far for one invoice (none if disputed)."""
        if inv["disputed"]:
            return []
        due = inv["issued"] + timedelta(days=inv["credit_days"])
        pay_day = max(inv["issued"], due + timedelta(days=round(self.rng.gauss(late_mean, 6))))
        rows = []
        for i, part in enumerate(self.payment_parts(inv["amount"], part_p)):
            when = pay_day + timedelta(days=20 * i)
            if when > self.today:
                break  # still unpaid as of today
            self.pay_ref += 1
            linked = self.rng.random() > 0.15  # some payments don't name an invoice
            rows.append(
                {
                    "txn_type": self.rng.choice(["payment", "Payment", "receipt"]),
                    "invoice_id": inv["id"] if linked else "",
                    "customer": name,
                    "date": self.fmt_date(when),
                    "amount": self.fmt_amount(part),
                    "txn_id": f"UPI{self.pay_ref}",
                    "credit_days": "",
                    "disputed": "",
                }
            )
        return rows

    def clean_rows(self) -> list[dict[str, str]]:
        """Invoices and payments for every customer profile, shuffled."""
        rows: list[dict[str, str]] = []
        for name, count, typical, late_mean, part_p, disp_p in PROFILES:
            for _ in range(count):
                row, facts = self.invoice(name, typical, disp_p)
                rows.append(row)
                rows += self.payments(name, facts, late_mean, part_p)
        self.rng.shuffle(rows)
        return rows


def _row(
    txn: str,
    inv: str,
    customer: str,
    day: str,
    amount: str,
    ref: str = "",
    credit: str = "",
    disputed: str = "",
) -> dict[str, str]:
    return dict(zip(FIELDS, [txn, inv, customer, day, amount, ref, credit, disputed], strict=True))


def messy_rows(today: date) -> list[dict[str, str]]:
    """Rows the app must quarantine (8) or handle as an advance (the last one)."""
    future = (today + timedelta(days=12)).isoformat()
    recent = (today - timedelta(days=2)).isoformat()
    return [
        _row("invoice", "INV-0003", "Shree Ganesh Traders", "05-11-2026", "9000", "", "30", "no"),
        _row("invoice", "INV-9001", "Royal Bakers", future, "4,500", "", "30", "no"),
        _row("payment", "INV-7777", "Patil Hardware Stores", "01/12/2026", "5000", "UPI9001"),
        _row("invoice", "INV-9002", "Sai Krupa Kirana", "2026-11-20", "abc", "", "30", "no"),
        _row("invoice", "INV-9003", "", "2026-11-21", "3200", "", "30", "no"),
        _row("@SUM(1+1)", "INV-9004", "Royal Bakers", "2026-11-22", "1500"),
        _row("payment", "", "Kulkarni Medicals", "31/02/2026", "2000", "UPI9002"),
        _row("invoice", "INV-9005", "Pune Fresh Mart", "2026-10-10", "-500", "", "30", "no"),
        _row("payment", "", "Green Leaf Restaurant", recent, "25000", "UPI9003"),
    ]


def build_rows(today: date = SAMPLE_REFERENCE_DATE, seed: int = 42) -> list[dict[str, str]]:
    """The full sample ledger: realistic rows followed by deliberately messy ones."""
    return LedgerGenerator(today, seed).clean_rows() + messy_rows(today)


def write_csv(rows: list[dict[str, str]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    rows = build_rows()
    write_csv(rows, OUT)
    print(f"Wrote {len(rows)} rows to {OUT}")


if __name__ == "__main__":
    main()
