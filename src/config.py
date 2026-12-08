"""Central constants and tunable business rules for KhataPulse.

Every threshold used by the decision logic lives here so the rules are easy to
audit, explain and change without touching the algorithms.
"""

from __future__ import annotations

from datetime import date

# --- MSMED Act, 2006 (Sections 15-16): payment owed to a micro/small supplier
# --- must be made within the agreed period, which can never exceed 45 days.
MSMED_LIMIT_DAYS = 45
MSMED_WARNING_START_DAY = 38

# --- Ingestion limits (protect the app from oversized / hostile uploads).
MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_ROWS = 50_000
MAX_CUSTOMER_NAME_LEN = 80
MAX_ID_LEN = 40
MIN_VALID_DATE = date(2000, 1, 1)
MAX_AMOUNT = 1_000_000_000  # ₹100 crore per row is treated as a typo

DEFAULT_CREDIT_DAYS = 30
MAX_CREDIT_DAYS = 180

# Sample data is generated relative to this date so the demo never "ages".
SAMPLE_REFERENCE_DATE = date(2026, 12, 8)

REQUIRED_COLUMNS = ("txn_type", "invoice_id", "customer", "date", "amount")
OPTIONAL_COLUMNS = ("txn_id", "credit_days", "disputed", "phone")

# Common header spellings mapped to the canonical schema.
COLUMN_ALIASES = {
    "type": "txn_type",
    "transaction_type": "txn_type",
    "invoice_no": "invoice_id",
    "invoice_number": "invoice_id",
    "bill_no": "invoice_id",
    "bill_id": "invoice_id",
    "party": "customer",
    "buyer": "customer",
    "customer_name": "customer",
    "txn_date": "date",
    "amt": "amount",
    "payment_id": "txn_id",
    "reference": "txn_id",
    "mobile": "phone",
    "phone_number": "phone",
    "whatsapp": "phone",
}

# --- Ageing buckets (days since invoice date).
AGE_BUCKETS = ("0-30", "31-45", "46-90", "90+")
AGE_BUCKET_EDGES = (-1, 30, 45, 90, float("inf"))

# --- Customer reliability score (0 = unreliable, 1 = always pays on time).
W_LATENESS = 0.60
W_PARTIAL = 0.25
W_DISPUTE = 0.15
LATENESS_CAP_DAYS = 90  # lateness beyond this counts the same as 90 days
PRIOR_SCORE = 0.5  # neutral score for customers with little history
PRIOR_WEIGHT = 2  # history needed before the data outweighs the prior

# --- Priority & tone.
RISK_FLOOR = 0.05  # even a reliable payer never fully drops off the queue
FIRM_AFTER_OVERDUE_DAYS = 15
LOW_RELIABILITY = 0.40
ESCALATE_AFTER_AGE_DAYS = 60

# --- Credit guardrail.
LIMIT_MIN_MULTIPLIER = 0.25  # limit for a score of 0
LIMIT_MAX_MULTIPLIER = 1.50  # limit for a score of 1
CAUTION_UTILISATION = 0.80
HARD_STOP_AGE_DAYS = 90
HARD_STOP_OVERDUE_DAYS = 60

# --- Cash-flow forecast.
CASHFLOW_HORIZON_DAYS = 30
BUCKET_COLLECTION_FACTOR = {"0-30": 1.0, "31-45": 0.9, "46-90": 0.7, "90+": 0.4}

# --- Today's plan.
PLAN_TOP_CALLS = 3
PLAN_LOOKAHEAD_DAYS = 7
