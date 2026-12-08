"""End-to-end tests on the bundled sample ledger, including the Streamlit UI."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src import config
from src.ingest import LedgerSchemaError
from src.insights import call_first, todays_plan
from src.pipeline import analyse_ledger

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = (ROOT / "data" / "sample_ledger.csv").read_bytes()


def test_sample_ledger_end_to_end() -> None:
    result = analyse_ledger(SAMPLE, config.SAMPLE_REFERENCE_DATE, msme_registered=True)
    assert len(result.rejected) >= 8  # the deliberately messy rows
    assert not result.queue.empty
    assert result.queue["priority"].is_monotonic_decreasing
    assert (result.status["balance"] >= 0).all()
    assert (result.status["paid"] <= result.status["amount"] + 0.01).all()
    assert result.forecast["expected_amount"].sum() <= result.status["balance"].sum()
    # Today's plan: top callers first, then 45-day, stop-credit and dispute alerts.
    top3 = ", ".join(result.queue["customer"].head(3))
    assert result.plan[0].startswith(f"📞 Call {top3} first")
    assert any("45-day limit" in line for line in result.plan)
    assert any(line.startswith("🛑 Pause new credit") for line in result.plan)
    assert todays_plan(result.queue.iloc[0:0], result.status) == ["✅ No dues outstanding."]
    assert "Nothing is overdue" in call_first(result.queue.assign(priority=0.0))


def test_file_with_no_valid_invoices_raises() -> None:
    with pytest.raises(ValueError, match="No valid invoice"):
        analyse_ledger(
            b"txn_type,invoice_id,customer,date,amount\nfoo,1,A,2026-01-01,1\n",
            config.SAMPLE_REFERENCE_DATE,
            True,
        )


def test_wrong_columns_raise_schema_error() -> None:
    with pytest.raises(LedgerSchemaError):
        analyse_ledger(b"a,b\n1,2\n", config.SAMPLE_REFERENCE_DATE, True)


@pytest.fixture(scope="module")
def app() -> AppTest:
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=60).run()


def test_app_renders_all_tabs_without_errors(app: AppTest) -> None:
    assert not app.exception
    assert not app.error
    assert len(app.tabs) == 6
    assert app.metric[0].label == "Total outstanding"
    assert "₹" in app.code[0].value  # a reminder draft is shown
    # Offline-first: with no AI key the app says it is using verified templates.
    assert any("Offline template mode" in c.value for c in app.caption)
    # Today's plan, rank explanation and one-click WhatsApp are shown.
    assert any(s.value == "Today's plan" for s in app.subheader)
    assert any(c.value.startswith("Why #1:") for c in app.caption)
    assert len(app.get("link_button")) == 1
    # Error/fix view explains the deliberately broken demo rows.
    assert any("set aside" in w.value for w in app.warning)
    assert any("deliberately broken" in i.value for i in app.info)
    # Every input carries help text for screen readers and tooltips.
    labelled = [*app.selectbox, *app.slider, *app.number_input, *app.text_input, *app.date_input]
    assert labelled and all(w.help for w in labelled)


def test_app_hindi_reminder_and_credit_check(app: AppTest) -> None:
    language = next(s for s in app.selectbox if s.label == "Language")
    language.set_value("हिन्दी (Hindi)").run()
    assert "जी" in app.code[0].value
    app.button[-1].click().run()  # form submit: check credit for the first customer
    assert not app.exception
    assert any(word in str(m.value) for m in app.markdown for word in ("limit", "Exposure"))
    # Switching to upload mode without a file shows a clear prompt, not an error.
    app.sidebar.radio[0].set_value("Upload my CSV").run()
    assert not app.exception and not app.error
    assert any("Upload your ledger CSV" in i.value for i in app.info)
