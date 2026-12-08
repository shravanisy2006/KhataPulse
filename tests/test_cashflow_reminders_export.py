"""Cash-flow forecast, what-if simulator, reminders, Gemini fallback and export safety."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock

import pandas as pd
import pytest
import requests

from src import reminders
from src.cashflow import forecast_inflows, simulate_recovery, weekly_inflows
from src.exporting import neutralise_cell, to_safe_csv, try_safe_csv
from src.reminders import (
    build_reminder,
    format_inr,
    format_inr_short,
    polish_with_gemini,
    whatsapp_link,
)
from src.scoring import reliability_scores
from tests.conftest import AS_OF, status_from


def _d(days_ago: int) -> str:
    return (AS_OF - timedelta(days=days_ago)).isoformat()


@pytest.fixture
def forecast() -> pd.DataFrame:
    status = status_from(
        f"invoice,I1,A,{_d(20)},1000,,30,no\n"  # due in 10 days, 0-30
        f"invoice,I2,A,{_d(40)},2000,,30,no\n"  # 31-45
        f"invoice,I3,A,{_d(100)},4000,,30,no\n"  # 90+
        f"invoice,I4,A,{_d(10)},9000,,30,yes\n"  # disputed: excluded
    )
    return forecast_inflows(status, reliability_scores(status), AS_OF)


def test_forecast_excludes_disputed_and_stays_in_horizon(forecast: pd.DataFrame) -> None:
    assert "I4" not in forecast["invoice_id"].tolist()
    assert (forecast["expected_date"] > pd.Timestamp(AS_OF)).all()
    assert forecast["probability"].between(0, 1).all()
    assert forecast["expected_amount"].le(forecast["balance"]).all()


def test_weekly_inflows_sum_matches(forecast: pd.DataFrame) -> None:
    weekly = weekly_inflows(forecast)
    in_window = forecast.loc[forecast["week"] != "Later", "expected_amount"].sum()
    assert weekly["expected_inflow"].sum() == pytest.approx(in_window)


def test_what_if_never_below_baseline_and_full_recovery(forecast: pd.DataFrame) -> None:
    zero = simulate_recovery(forecast, 0, 0)
    assert zero.scenario == zero.baseline and zero.uplift == 0
    full = simulate_recovery(forecast, 100, 100)
    assert full.scenario >= full.baseline
    assert full.scenario >= 2000 + 4000  # all 31-45 and 90+ balances recovered


@pytest.mark.parametrize("pct", [-1, 101])
def test_what_if_rejects_bad_percent(forecast: pd.DataFrame, pct: int) -> None:
    with pytest.raises(ValueError):
        simulate_recovery(forecast, pct, 0)


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0, "0"),
        (999, "999"),
        (1000, "1,000"),
        (100000, "1,00,000"),
        (1234567.5, "12,34,567.50"),
        (-25000, "-25,000"),
        (99.999, "100"),
    ],
)
def test_format_inr(value: float, text: str) -> None:
    assert format_inr(value) == text


@pytest.mark.parametrize(
    ("value", "text"),
    [(950, "₹950"), (99999, "₹99,999"), (1043450, "₹10.43 L"), (25000000, "₹2.50 Cr"), (-150000, "-₹1.50 L")],
)
def test_format_inr_short(value: float, text: str) -> None:
    assert format_inr_short(value) == text


@pytest.mark.parametrize("lang", ["en", "hi", "mr"])
@pytest.mark.parametrize("tone", ["gentle", "firm", "final", "none"])
def test_reminder_contains_key_facts(lang: str, tone: str) -> None:
    text = build_reminder(
        customer="Asha Stores",
        amount=125000,
        invoice_count=2,
        oldest_invoice="INV-7",
        days_overdue=12,
        tone=tone,
        lang=lang,
        shop="My Shop",
        msme_registered=True,
    )
    assert "₹1,25,000" in text and "INV-7" in text and "Asha Stores" in text


def test_msmed_clause_only_when_registered() -> None:
    kwargs = dict(
        customer="A",
        amount=1,
        invoice_count=1,
        oldest_invoice="I",
        days_overdue=50,
        tone="final",
        lang="en",
        shop="S",
    )
    assert "MSMED" in build_reminder(**kwargs, msme_registered=True)
    assert "MSMED" not in build_reminder(**kwargs, msme_registered=False)


def test_reminder_safety_language_and_whatsapp_link() -> None:
    link = whatsapp_link("Pay ₹1,000 & INV-1?", "9876543210")
    assert link.startswith("https://wa.me/919876543210?text=")
    assert "&" not in link.split("?text=")[1] and " " not in link  # message fully URL-encoded
    assert whatsapp_link("hi", "12345") == "https://wa.me/?text=hi"  # invalid: user picks contact
    assert whatsapp_link("hi") == "https://wa.me/?text=hi"
    text = build_reminder(
        customer="{shop}\x00Evil",
        amount=1,
        invoice_count=1,
        oldest_invoice="I",
        days_overdue=1,
        tone="gentle",
        lang="en",
        shop="S",
        msme_registered=False,
    )
    assert "{" not in text and "\x00" not in text
    with pytest.raises(ValueError):
        build_reminder(
            customer="A",
            amount=1,
            invoice_count=1,
            oldest_invoice="I",
            days_overdue=1,
            tone="gentle",
            lang="fr",
            shop="S",
            msme_registered=False,
        )


def test_gemini_fallback_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    text, note = polish_with_gemini("hello ₹100", ["₹100"])
    assert text == "hello ₹100" and "no AI key" in note


def _mock_response(text: str) -> MagicMock:
    response = MagicMock()
    response.json.return_value = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
    response.raise_for_status.return_value = None
    return response


def test_gemini_success_and_fact_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    good = _mock_response("Kindly pay ₹100 for INV-1.")
    monkeypatch.setattr(reminders.requests, "post", lambda *a, **k: good)
    text, note = polish_with_gemini("pay ₹100 INV-1", ["₹100", "INV-1"])
    assert text == "Kindly pay ₹100 for INV-1." and "verified" in note

    monkeypatch.setattr(reminders.requests, "post", lambda *a, **k: _mock_response("Kindly pay ₹1000."))
    text, note = polish_with_gemini("pay ₹100 INV-1", ["₹100", "INV-1"])
    assert text == "pay ₹100 INV-1" and "template" in note


def test_gemini_network_error_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    def boom(*args: object, **kwargs: object) -> None:
        raise requests.Timeout("slow")

    monkeypatch.setattr(reminders.requests, "post", boom)
    text, note = polish_with_gemini("original", ["original"])
    assert text == "original" and "unavailable" in note

    rate_limited = MagicMock()  # HTTP 429 from the API must also fall back
    rate_limited.raise_for_status.side_effect = requests.HTTPError("429 Too Many Requests")
    monkeypatch.setattr(reminders.requests, "post", lambda *a, **k: rate_limited)
    text, note = polish_with_gemini("original", ["original"])
    assert text == "original" and "unavailable" in note


@pytest.mark.parametrize("cell", ['=HYPERLINK("x")', "+1", "-2", "@SUM(1)", "\tcmd"])
def test_formula_injection_neutralised(cell: str) -> None:
    assert neutralise_cell(cell).startswith("'")


def test_safe_csv_keeps_numbers_and_plain_text() -> None:
    frame = pd.DataFrame({"name": ["=cmd", "Asha"], "amount": [-50.0, 10.0]})
    text = to_safe_csv(frame).decode("utf-8-sig")
    assert "'=cmd" in text and "-50.0" in text and "Asha" in text
    assert try_safe_csv(frame) == to_safe_csv(frame)

    class Broken:  # a cell that cannot be turned into text
        def __str__(self) -> str:
            raise ValueError("bad cell")

    assert try_safe_csv(pd.DataFrame({"x": [Broken()]})) is None  # caller shows an error message
