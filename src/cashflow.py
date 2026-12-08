"""30-day expected cash inflow and the what-if recovery simulator."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import numpy as np
import pandas as pd

from src import config

FORECAST_COLUMNS = [
    "invoice_id",
    "customer",
    "bucket",
    "balance",
    "expected_date",
    "probability",
    "expected_amount",
    "week",
]


def forecast_inflows(
    status: pd.DataFrame,
    reliability: pd.DataFrame,
    as_of: date,
    horizon_days: int = config.CASHFLOW_HORIZON_DAYS,
) -> pd.DataFrame:
    """Expected collection for each open, undisputed invoice.

    expected_date   = max(tomorrow, due_date + customer's average days late)
    probability     = reliability * bucket_factor   (0-30: 1.0, 31-45: 0.9,
                                                     46-90: 0.7, 90+: 0.4)
    expected_amount = balance * probability, only if expected_date is within the horizon
    Disputed invoices are excluded: money under dispute is not forecast.
    """
    today = pd.Timestamp(as_of)
    open_inv = status[status["is_open"] & ~status["disputed"]].copy()
    rel = reliability.set_index("customer")
    open_inv["reliability"] = open_inv["customer"].map(rel["reliability"]).fillna(config.PRIOR_SCORE)
    avg_late = open_inv["customer"].map(rel["avg_days_late"]).fillna(0.0).round().astype(int)

    expected = open_inv["due_date"] + pd.to_timedelta(avg_late, unit="D")
    open_inv["expected_date"] = expected.where(expected > today, today + pd.Timedelta(days=1))
    factor = open_inv["bucket"].map(config.BUCKET_COLLECTION_FACTOR).fillna(0.0).astype(float)
    open_inv["probability"] = (open_inv["reliability"] * factor).clip(0, 1).round(3)
    in_window = open_inv["expected_date"] <= today + pd.Timedelta(days=horizon_days)
    open_inv["expected_amount"] = np.where(
        in_window, open_inv["balance"] * open_inv["probability"], 0.0
    ).round(2)
    days_ahead = (open_inv["expected_date"] - today).dt.days
    open_inv["week"] = np.where(in_window, "Week " + ((days_ahead - 1) // 7 + 1).astype(str), "Later")
    return open_inv[FORECAST_COLUMNS].reset_index(drop=True)


def weekly_inflows(forecast: pd.DataFrame) -> pd.DataFrame:
    """Expected inflow per week inside the horizon."""
    weeks = forecast[forecast["week"] != "Later"]
    totals = weeks.groupby("week")["expected_amount"].sum().round(2)
    order = sorted(totals.index, key=lambda w: int(w.split()[-1]))
    return totals.reindex(order).rename("expected_inflow").to_frame()


@dataclass(frozen=True)
class WhatIfResult:
    """Baseline vs simulated 30-day inflow."""

    baseline: float
    scenario: float

    @property
    def uplift(self) -> float:
        return round(self.scenario - self.baseline, 2)


def simulate_recovery(forecast: pd.DataFrame, pct_31_45: int, pct_over_45: int) -> WhatIfResult:
    """What if follow-ups recover a share of the 31-45 and 45+ day dues within 30 days?

    For each invoice in those buckets the simulated inflow is
    max(baseline expected amount, balance * recovery %), so the scenario is never
    worse than the baseline.
    """
    for pct in (pct_31_45, pct_over_45):
        if not 0 <= pct <= 100:
            raise ValueError("Recovery percentage must be between 0 and 100.")
    target_pct = np.select(
        [forecast["bucket"] == "31-45", forecast["bucket"].isin(["46-90", "90+"])],
        [pct_31_45 / 100, pct_over_45 / 100],
        default=0.0,
    )
    simulated = np.maximum(forecast["expected_amount"], forecast["balance"] * target_pct)
    return WhatIfResult(
        baseline=round(float(forecast["expected_amount"].sum()), 2),
        scenario=round(float(simulated.sum()), 2),
    )
