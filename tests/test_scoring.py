"""Reliability, priority, tone, cadence and credit guardrail tests."""

from __future__ import annotations

from datetime import timedelta

import pandas as pd
import pytest

from src import config
from src.scoring import (
    build_call_queue,
    check_credit,
    choose_tone,
    credit_limit_for,
    explain_priority,
    next_action,
    priority_score,
    reliability_scores,
)
from tests.conftest import AS_OF, status_from


def _d(days_ago: int) -> str:
    return (AS_OF - timedelta(days=days_ago)).isoformat()


def _ledger() -> str:
    good = "".join(
        f"invoice,G{i},Good,{_d(100 - i * 10)},1000,,30,no\n"
        f"payment,G{i},Good,{_d(70 - i * 10)},1000,PG{i},,\n"
        for i in range(4)
    )
    bad = (
        f"invoice,B1,Bad,{_d(120)},5000,,30,no\n"
        f"payment,B1,Bad,{_d(40)},2000,PB1,,\n"
        f"invoice,B2,Bad,{_d(80)},4000,,30,yes\n"
    )
    return good + bad + f"invoice,N1,New,{_d(5)},800,,30,no\n"


@pytest.fixture
def scored() -> tuple[pd.DataFrame, pd.DataFrame]:
    status = status_from(_ledger())
    rel = reliability_scores(status)
    return status, rel


def test_reliable_payer_scores_higher(scored: tuple[pd.DataFrame, pd.DataFrame]) -> None:
    _, rel = scored
    by = rel.set_index("customer")["reliability"]
    assert by["Good"] == pytest.approx((4 * 1.0 + 2 * 0.5) / 6, abs=1e-3)  # 4 perfect invoices + prior
    assert by["Bad"] < 0.5
    assert by["Good"] > by["Bad"]


def test_customer_without_evidence_gets_neutral_prior(scored: tuple[pd.DataFrame, pd.DataFrame]) -> None:
    _, rel = scored
    assert rel.set_index("customer").loc["New", "reliability"] == config.PRIOR_SCORE


def test_reliability_is_bounded(scored: tuple[pd.DataFrame, pd.DataFrame]) -> None:
    _, rel = scored
    assert rel["reliability"].between(0, 1).all()
    assert rel["why"].str.contains("based on").all()


@pytest.mark.parametrize(
    ("outstanding", "overdue", "rel", "expected"),
    [
        (1000, 0, 0.2, 0.0),
        (1000, -5, 0.2, 0.0),
        (0, 10, 0.2, 0.0),
        (1000, 10, 0.2, 8000.0),
        (1000, 10, 1.0, 500.0),
    ],
)
def test_priority_formula_and_floor(outstanding: float, overdue: int, rel: float, expected: float) -> None:
    assert priority_score(outstanding, overdue, rel) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("age", "overdue", "rel", "tone"),
    [
        (20, -5, 0.9, "none"),
        (35, 5, 0.9, "gentle"),
        (44, 16, 0.9, "firm"),
        (35, 5, 0.3, "firm"),
        (46, 1, 0.9, "final"),
    ],
)
def test_tone_rules(age: int, overdue: int, rel: float, tone: str) -> None:
    assert choose_tone(age, overdue, rel) == tone


def test_cadence_escalates_and_mentions_samadhaan_only_for_msme() -> None:
    assert "Samadhaan" in next_action("final", 70, 40, msme_registered=True)
    assert "Samadhaan" not in next_action("final", 70, 40, msme_registered=False)
    assert "45-day" in next_action("none", 40, -2, msme_registered=True)


def test_queue_excludes_disputed_and_ranks_by_priority(scored: tuple[pd.DataFrame, pd.DataFrame]) -> None:
    status, rel = scored
    queue = build_call_queue(status, rel, pd.Series(dtype=float), msme_registered=True)
    bad = queue.set_index("customer").loc["Bad"]
    assert bad["outstanding"] == 3000  # disputed B2 excluded
    assert bad["disputed_amount"] == 4000
    assert queue.iloc[0]["customer"] == "Bad"
    assert queue["rank"].tolist() == list(range(1, len(queue) + 1))
    assert queue.set_index("customer").loc["New", "tone"] == "none"
    assert explain_priority(250000, 12, 0.7) == (
        "₹2,50,000 outstanding × 12 days overdue × risk 0.30 (reliability 0.70)"
    )
    assert explain_priority(1000, 0, 0.7).startswith("Not overdue")


def test_credit_limit_scales_with_reliability() -> None:
    assert credit_limit_for(0.0, 100000) == 25000
    assert credit_limit_for(1.0, 100000) == 150000


def test_credit_guardrail_verdicts(scored: tuple[pd.DataFrame, pd.DataFrame]) -> None:
    status, rel = scored
    queue = build_call_queue(status, rel, pd.Series(dtype=float), msme_registered=True)
    assert check_credit("Bad", 1000, 100000, queue, rel).verdict == "STOP CREDIT"
    assert check_credit("Good", 5000, 100000, queue, rel).verdict == "OK TO EXTEND"
    near = check_credit("Good", 120000, 100000, queue, rel)
    assert near.verdict == "CAUTION"
    over = check_credit("Good", 500000, 100000, queue, rel)
    assert over.verdict == "STOP CREDIT" and "exceeds" in " ".join(over.reasons)
    new = check_credit("Brand New Co", 10000, 100000, queue, rel)
    assert new.reliability == config.PRIOR_SCORE and "New customer" in new.reasons[0]


@pytest.mark.parametrize("amount", [0, -10, float("nan"), float("inf")])
def test_credit_guardrail_rejects_invalid_amount(
    scored: tuple[pd.DataFrame, pd.DataFrame], amount: float
) -> None:
    status, rel = scored
    queue = build_call_queue(status, rel, pd.Series(dtype=float), msme_registered=True)
    with pytest.raises(ValueError):
        check_credit("Good", amount, 100000, queue, rel)
