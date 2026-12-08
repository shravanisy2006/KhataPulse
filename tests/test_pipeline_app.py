"""End-to-end tests on the bundled sample ledger, including the Streamlit UI."""
from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src import config
from src.ingest import LedgerSchemaError
from src.pipeline import analyse_ledger

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = (ROOT / "data" / "sample_ledger.csv").read_bytes()


def test_sample_ledger_end_to_end():
    result = analyse_ledger(SAMPLE, config.SAMPLE_REFERENCE_DATE, msme_registered=True)
    assert len(result.rejected) >= 8  # the deliberately messy rows
    assert not result.queue.empty
    assert result.queue["priority"].is_monotonic_decreasing
    assert (result.status["balance"] >= 0).all()
    assert (result.status["paid"] <= result.status["amount"] + 0.01).all()
    assert result.forecast["expected_amount"].sum() <= result.status["balance"].sum()


def test_file_with_no_valid_invoices_raises():
    with pytest.raises(ValueError, match="No valid invoice"):
        analyse_ledger(b"txn_type,invoice_id,customer,date,amount\nfoo,1,A,2026-01-01,1\n",
                       config.SAMPLE_REFERENCE_DATE, True)


def test_wrong_columns_raise_schema_error():
    with pytest.raises(LedgerSchemaError):
        analyse_ledger(b"a,b\n1,2\n", config.SAMPLE_REFERENCE_DATE, True)


@pytest.fixture(scope="module")
def app() -> AppTest:
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()


def test_app_renders_all_tabs_without_errors(app):
    assert not app.exception
    assert not app.error
    assert len(app.tabs) == 6
    assert app.metric[0].label == "Total outstanding"
    assert "₹" in app.code[0].value  # a reminder draft is shown


def test_app_hindi_reminder_and_credit_check(app):
    language = next(s for s in app.selectbox if s.label == "Language")
    language.set_value("हिन्दी (Hindi)").run()
    assert "जी" in app.code[0].value
    app.button[-1].click().run()  # form submit: check credit for the first customer
    assert not app.exception
    assert any(word in str(m.value) for m in app.markdown for word in ("limit", "Exposure"))
