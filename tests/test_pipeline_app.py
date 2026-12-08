"""End-to-end tests on the bundled sample ledger, including the Streamlit UI."""

from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from src import config
from src.ingest import LedgerSchemaError
from src.insights import call_first, msmed_meter, spotlight, todays_plan
from src.ledger import LIFECYCLE_STAGES
from src.pipeline import analyse_ledger
from src.scoring import choose_tone, next_action, priority_score
from ui_style import reliability_badge, spotlight_html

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
    # Vectorised decisions match the documented scalar rules row for row.
    for row in result.queue.itertuples():
        assert row.priority == pytest.approx(
            priority_score(row.outstanding, row.days_overdue, row.reliability)
        )
        expected_tone = choose_tone(row.max_age_days, row.days_overdue, row.reliability)
        assert row.tone == (expected_tone if row.outstanding > 0 else "none")
        if row.outstanding > 0:
            assert row.next_action == next_action(row.tone, row.max_age_days, row.days_overdue, True)
    # Every bill has exactly one lifecycle stage; settled bills are never chased.
    assert set(result.status["lifecycle"]) <= set(LIFECYCLE_STAGES)
    assert (result.status.loc[~result.status["is_open"], "lifecycle"] == "Settled").all()
    assert (
        result.status.loc[result.status["is_open"] & result.status["disputed"], "lifecycle"]
        == "Disputed — on hold"
    ).all()
    # 45-day meter splits all open money into Safe / Watch / Breach bands.
    bands = msmed_meter(result.status)
    assert [b["label"] for b in bands] == ["Safe", "Watch", "MSMED breach"]
    open_total = result.status.loc[result.status["is_open"], "balance"].sum()
    assert sum(b["amount"] for b in bands) == pytest.approx(open_total)
    # Spotlight is the #1 customer; no-one overdue means no spotlight.
    top = spotlight(result.queue, result.status)
    assert top is not None and top["customer"] == result.queue.iloc[0]["customer"] and top["rank"] == 1
    assert spotlight(result.queue.assign(priority=0.0), result.status) is None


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
    # Ledger-themed overview cards render; customer text is HTML-escaped (no injection).
    assert any("45-day MSMED meter" in m.value for m in app.markdown)
    assert any("Kacchi parchi" in m.value for m in app.markdown)
    entry = {
        "customer": "<script>x</script>",
        "pending": 1.0,
        "age_days": 50,
        "part_payments": 0,
        "rank": 1,
        "window": "Breached",
        "tone": "final",
        "next_action": "<b>go</b>",
    }
    html = spotlight_html(entry)
    assert "<script>" not in html and "&lt;script&gt;" in html and "&lt;b&gt;go" in html
    assert [reliability_badge(x) for x in (0.9, 0.6, 0.2)] == ["🟢 Reliable", "🟡 Average", "🔴 Risky"]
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
