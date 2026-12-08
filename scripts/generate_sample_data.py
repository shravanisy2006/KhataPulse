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
TODAY = SAMPLE_REFERENCE_DATE
rng = random.Random(42)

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


def fmt_date(day: date) -> str:
    return day.strftime(rng.choice(DATE_STYLES))


def fmt_amount(value: float) -> str:
    style = rng.random()
    if style < 0.25:
        return f"₹{value:,.0f}"
    if style < 0.35:
        return f"Rs. {value:,.0f}"
    return f"{value:.0f}"


def main() -> None:
    rows: list[dict[str, str]] = []
    pay_ref = 1000
    inv_no = 1
    for name, count, typical, late_mean, part_p, disp_p in PROFILES:
        for _ in range(count):
            issued = TODAY - timedelta(days=rng.randint(3, 170))
            amount = round(typical * rng.uniform(0.6, 1.4), -1)
            credit_days = rng.choice([15, 30, 30, 45])
            disputed = rng.random() < disp_p
            invoice_id = f"INV-{inv_no:04d}"
            inv_no += 1
            rows.append({
                "txn_type": "invoice", "invoice_id": invoice_id, "customer": name,
                "date": fmt_date(issued), "amount": fmt_amount(amount),
                "txn_id": "", "credit_days": str(credit_days),
                "disputed": "yes" if disputed else "no",
            })
            if disputed:
                continue
            due = issued + timedelta(days=credit_days)
            pay_day = max(issued, due + timedelta(days=round(rng.gauss(late_mean, 6))))
            parts = [amount]
            if rng.random() < part_p:
                first = round(amount * rng.uniform(0.3, 0.7), -1)
                parts = [first, amount - first]
            for i, part in enumerate(parts):
                when = pay_day + timedelta(days=20 * i)
                if when > TODAY:
                    break  # still unpaid as of today
                pay_ref += 1
                linked = rng.random() > 0.15  # some payments don't name an invoice
                rows.append({
                    "txn_type": rng.choice(["payment", "Payment", "receipt"]),
                    "invoice_id": invoice_id if linked else "", "customer": name,
                    "date": fmt_date(when), "amount": fmt_amount(part),
                    "txn_id": f"UPI{pay_ref}", "credit_days": "", "disputed": "",
                })

    rng.shuffle(rows)
    # Deliberately messy rows that the app must quarantine or handle.
    rows += [
        {"txn_type": "invoice", "invoice_id": "INV-0003", "customer": "Shree Ganesh Traders",
         "date": "05-11-2026", "amount": "9000", "txn_id": "", "credit_days": "30", "disputed": "no"},
        {"txn_type": "invoice", "invoice_id": "INV-9001", "customer": "Royal Bakers",
         "date": (TODAY + timedelta(days=12)).isoformat(), "amount": "4,500", "txn_id": "",
         "credit_days": "30", "disputed": "no"},
        {"txn_type": "payment", "invoice_id": "INV-7777", "customer": "Patil Hardware Stores",
         "date": "01/12/2026", "amount": "5000", "txn_id": "UPI9001", "credit_days": "", "disputed": ""},
        {"txn_type": "invoice", "invoice_id": "INV-9002", "customer": "Sai Krupa Kirana",
         "date": "2026-11-20", "amount": "abc", "txn_id": "", "credit_days": "30", "disputed": "no"},
        {"txn_type": "invoice", "invoice_id": "INV-9003", "customer": "",
         "date": "2026-11-21", "amount": "3200", "txn_id": "", "credit_days": "30", "disputed": "no"},
        {"txn_type": "@SUM(1+1)", "invoice_id": "INV-9004", "customer": "Royal Bakers",
         "date": "2026-11-22", "amount": "1500", "txn_id": "", "credit_days": "", "disputed": ""},
        {"txn_type": "payment", "invoice_id": "", "customer": "Kulkarni Medicals",
         "date": "31/02/2026", "amount": "2000", "txn_id": "UPI9002", "credit_days": "", "disputed": ""},
        {"txn_type": "invoice", "invoice_id": "INV-9005", "customer": "Pune Fresh Mart",
         "date": "2026-10-10", "amount": "-500", "txn_id": "", "credit_days": "30", "disputed": "no"},
        {"txn_type": "payment", "invoice_id": "", "customer": "Green Leaf Restaurant",
         "date": (TODAY - timedelta(days=2)).isoformat(), "amount": "25000", "txn_id": "UPI9003",
         "credit_days": "", "disputed": ""},
    ]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"Wrote {len(rows)} rows to {OUT}")


if __name__ == "__main__":
    main()
