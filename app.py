"""Udhaar Recovery Desk — Streamlit UI.

All business logic lives in `src/`; this file only collects inputs and renders.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import streamlit as st

from src import config
from src.cashflow import simulate_recovery, weekly_inflows
from src.exporting import to_safe_csv
from src.ingest import LedgerSchemaError
from src.pipeline import LedgerAnalysis, analyse_ledger
from src.reminders import (
    LANGUAGES,
    build_reminder,
    clean_text,
    format_inr,
    format_inr_short,
    gemini_configured,
    polish_with_gemini,
)
from src.scoring import check_credit

SAMPLE_PATH = Path(__file__).parent / "data" / "sample_ledger.csv"
STATUS_LABEL = {"Breached": "⛔ Breached", "Approaching": "⚠️ Approaching", "Within": "✅ Within"}
TONE_LABEL = {"none": "— Not due", "gentle": "🙂 Gentle", "firm": "❗ Firm", "final": "⛔ Final notice"}
MONEY = st.column_config.NumberColumn(format="₹ %.0f")

st.set_page_config(page_title="Udhaar Recovery Desk", page_icon="📒", layout="wide")


@st.cache_data(show_spinner="Reading your ledger…", max_entries=8)
def run_analysis(data: bytes, as_of: date, msme_registered: bool) -> LedgerAnalysis:
    """Cached wrapper so widget changes don't recompute the whole ledger."""
    return analyse_ledger(data, as_of, msme_registered)


def sidebar() -> tuple[bytes | None, date, bool, str, float]:
    """Collect all user inputs."""
    st.sidebar.header("1. Your ledger")
    source = st.sidebar.radio(
        "Data source", ["Sample ledger (demo)", "Upload my CSV"], help="Try the demo first."
    )
    data: bytes | None = None
    if source == "Upload my CSV":
        upload = st.sidebar.file_uploader("Ledger CSV (max 5 MB)", type=["csv"])
        data = upload.getvalue() if upload else None
        default_day = date.today()
    else:
        data = SAMPLE_PATH.read_bytes()
        default_day = config.SAMPLE_REFERENCE_DATE
    st.sidebar.download_button(
        "Download CSV template (sample)", SAMPLE_PATH.read_bytes(),
        file_name="udhaar_template.csv", mime="text/csv",
    )

    st.sidebar.header("2. Settings")
    as_of = st.sidebar.date_input("Calculate dues as of", value=default_day, key=f"asof-{source}")
    shop = clean_text(st.sidebar.text_input("Your shop name", value="My Shop", max_chars=60))
    msme = st.sidebar.checkbox(
        "I am a Udyam-registered micro/small enterprise", value=True,
        help="If ticked, final notices cite the 45-day rule of the MSMED Act, 2006.",
    )
    base_limit = st.sidebar.number_input(
        "Standard credit limit per customer (₹)", min_value=1000, max_value=10_000_000,
        value=100_000, step=5000,
    )
    return data, as_of, msme, shop, float(base_limit)


def headline(result: LedgerAnalysis) -> None:
    """Top-line KPIs."""
    status = result.status
    open_inv = status[status["is_open"]]
    overdue = open_inv[open_inv["days_overdue"] > 0]["balance"].sum()
    breached = open_inv[open_inv["msmed_status"] == "Breached"]["balance"].sum()
    cols = st.columns(5)
    cols[0].metric("Total outstanding", format_inr_short(open_inv["balance"].sum()),
                   help=f"₹{format_inr(open_inv['balance'].sum())}")
    cols[1].metric("Overdue", format_inr_short(overdue), help=f"₹{format_inr(overdue)}")
    cols[2].metric("Past 45 days", format_inr_short(breached), help=f"₹{format_inr(breached)}")
    expected = round(result.forecast["expected_amount"].sum())
    cols[3].metric("Expected in 30 days", format_inr_short(expected), help=f"₹{format_inr(expected)}")
    cols[4].metric("Rows to fix", f"{len(result.rejected)} / {result.total_rows}")


QUEUE_COLUMN_CONFIG = {
    "rank": "#",
    "customer": "Customer",
    "outstanding": st.column_config.NumberColumn("Outstanding", format="₹ %.0f"),
    "days_overdue": "Days overdue",
    "reliability": st.column_config.ProgressColumn(
        "Reliability (0–1)", min_value=0.0, max_value=1.0, format="%.2f"),
    "window": "45-day window",
    "priority_index": st.column_config.ProgressColumn(
        "Priority (0–100)", min_value=0, max_value=100, format="%d"),
    "tone_label": "Tone",
    "next_action": "Next action",
    "disputed_amount": st.column_config.NumberColumn("Disputed", format="₹ %.0f"),
}


def render_queue_table(queue: pd.DataFrame) -> None:
    """Ranked call list with readable labels and a safe CSV download."""
    top = queue["priority"].max()
    queue["priority_index"] = (queue["priority"] / top * 100).round(0) if top > 0 else 0
    queue["window"] = queue["msmed_status"].map(STATUS_LABEL)
    queue["tone_label"] = queue["tone"].map(TONE_LABEL)
    st.dataframe(queue[list(QUEUE_COLUMN_CONFIG)], hide_index=True, width="stretch",
                 column_config=QUEUE_COLUMN_CONFIG)
    st.download_button(
        "Download call list (CSV)", to_safe_csv(queue.drop(columns=["window", "tone_label"])),
        file_name="call_today.csv", mime="text/csv",
    )


def reminder_for(row: pd.Series, language: str, shop: str, msme: bool) -> str:
    """Template reminder, replaced by a fact-checked AI version if the user asked for one."""
    message = build_reminder(
        customer=row["customer"], amount=row["outstanding"], invoice_count=row["invoice_count"],
        oldest_invoice=row["oldest_invoice"], days_overdue=row["days_overdue"], tone=row["tone"],
        lang=LANGUAGES[language], shop=shop, msme_registered=msme,
    )
    key = f"polished::{row['customer']}::{language}::{row['tone']}::{shop}::{msme}"
    if st.button("✨ Polish wording with AI", disabled=not gemini_configured(),
                 help="Needs GEMINI_API_KEY. Facts are verified; otherwise the template is kept."):
        must_keep = [f"₹{format_inr(row['outstanding'])}", str(row["oldest_invoice"])]
        st.session_state[key] = polish_with_gemini(message, must_keep)
    if key in st.session_state:
        message, note = st.session_state[key]
        st.caption(note)
    return message


def render_reminder_drafter(queue: pd.DataFrame, shop: str, msme: bool) -> None:
    """Pick a customer and language, then show a copy-ready reminder."""
    st.subheader("Draft a reminder")
    chase = queue[queue["outstanding"] > 0]
    if chase.empty:
        st.info("Only disputed amounts are open — resolve disputes first.")
        return
    left, right = st.columns(2)
    customer = left.selectbox("Customer", chase["customer"].tolist())
    language = right.selectbox("Language", list(LANGUAGES))
    row = chase[chase["customer"] == customer].iloc[0]
    message = reminder_for(row, language, shop, msme)
    st.markdown(f"**Tone:** {TONE_LABEL[row['tone']]} · **Next action:** {row['next_action']}")
    st.code(message, language=None, wrap_lines=True)
    st.caption("Use the copy icon at the top-right of the box to paste into WhatsApp or SMS.")


def call_today_tab(result: LedgerAnalysis, shop: str, msme: bool) -> None:
    """Ranked queue plus reminder drafting."""
    st.subheader("Who to call today")
    st.caption("Priority = outstanding × days overdue × (1 − reliability). Disputed bills are excluded.")
    if result.queue.empty:
        st.success("No dues outstanding. 🎉")
        return
    queue = result.queue.copy()
    render_queue_table(queue)
    render_reminder_drafter(queue, shop, msme)


def msmed_tab(result: LedgerAnalysis) -> None:
    """Invoices approaching or past the 45-day limit."""
    st.subheader("45-day MSMED watch")
    st.caption(f"Approaching = day {config.MSMED_WARNING_START_DAY}–{config.MSMED_LIMIT_DAYS} "
               f"since invoice; Breached = more than {config.MSMED_LIMIT_DAYS} days.")
    watch = result.status[result.status["msmed_status"].isin(["Approaching", "Breached"])].copy()
    if watch.empty:
        st.success("No open invoice is near the 45-day limit.")
        return
    watch["window"] = watch["msmed_status"].map(STATUS_LABEL)
    watch["days_info"] = [
        f"{left} day(s) left" if left >= 0 else f"{-left} day(s) past limit"
        for left in watch["msmed_days_left"]
    ]
    watch = watch.sort_values("msmed_days_left")
    st.dataframe(
        watch[["window", "days_info", "customer", "invoice_id", "invoice_date", "balance",
               "age_days", "disputed"]],
        hide_index=True, width="stretch",
        column_config={"window": "Status", "days_info": "Days left / past",
                       "invoice_date": st.column_config.DateColumn("Invoice date", format="DD-MM-YYYY"),
                       "balance": MONEY, "age_days": "Age (days)"},
    )


def credit_tab(result: LedgerAnalysis, base_limit: float) -> None:
    """Stop-credit guardrail for a proposed new credit sale."""
    st.subheader("Should I give more credit?")
    st.caption("Limit = standard limit × (0.25 + 1.25 × reliability). Exposure = open dues + new order.")
    new_label = "➕ New customer"
    names = sorted(result.reliability["customer"].tolist())
    with st.form("credit_check"):
        choice = st.selectbox("Customer", names + [new_label])
        new_name = st.text_input("New customer name (only if new)", max_chars=60)
        amount = st.number_input("New credit order amount (₹)", min_value=1.0,
                                 max_value=float(config.MAX_AMOUNT), value=25000.0, step=1000.0)
        submitted = st.form_submit_button("Check credit")
    if not submitted:
        return
    customer = clean_text(new_name) if choice == new_label else choice
    if not customer:
        st.error("Please enter the new customer's name.")
        return
    try:
        decision = check_credit(customer, amount, base_limit, result.queue, result.reliability)
    except ValueError as exc:
        st.error(str(exc))
        return
    show = {"STOP CREDIT": st.error, "CAUTION": st.warning, "OK TO EXTEND": st.success}
    show[decision.verdict](f"**{decision.verdict}** for {customer}")
    cols = st.columns(3)
    cols[0].metric("Credit limit", f"₹{format_inr(decision.credit_limit)}")
    cols[1].metric("Exposure after order", f"₹{format_inr(decision.exposure)}")
    cols[2].metric("Reliability", f"{decision.reliability:.2f}")
    for reason in decision.reasons:
        st.markdown(f"- {reason}")


def cashflow_tab(result: LedgerAnalysis) -> None:
    """30-day forecast and what-if simulator."""
    st.subheader("Expected cash in the next 30 days")
    st.caption("Expected = balance × reliability × age factor, landing on due date + the "
               "customer's usual delay. Disputed bills are not counted.")
    weekly = weekly_inflows(result.forecast)
    if weekly.empty:
        st.info("No collections expected in the next 30 days.")
    else:
        st.bar_chart(weekly, y="expected_inflow", y_label="₹ expected", x_label="Week")
        st.dataframe(weekly, width="stretch",
                     column_config={"expected_inflow": st.column_config.NumberColumn(
                         "Expected inflow", format="₹ %.0f")})

    st.subheader("What if I follow up harder?")
    left, right = st.columns(2)
    pct_mid = left.slider("Recover this % of 31–45 day dues", 0, 100, 50, step=5)
    pct_old = right.slider("Recover this % of dues older than 45 days", 0, 100, 30, step=5)
    sim = simulate_recovery(result.forecast, pct_mid, pct_old)
    cols = st.columns(3)
    cols[0].metric("Baseline (30 days)", f"₹{format_inr(round(sim.baseline))}")
    cols[1].metric("With follow-ups", f"₹{format_inr(round(sim.scenario))}",
                   delta=f"₹{format_inr(round(sim.uplift))} more")
    cols[2].metric("Extra cash unlocked", f"₹{format_inr(round(sim.uplift))}")


def ageing_tab(result: LedgerAnalysis) -> None:
    """Bucket totals and the reliability table with reasons."""
    st.subheader("Ageing of open dues (days since invoice)")
    open_inv = result.status[result.status["is_open"]]
    buckets = (open_inv.groupby("bucket")["balance"].sum()
               .reindex(list(config.AGE_BUCKETS), fill_value=0.0).rename("outstanding").to_frame())
    st.bar_chart(buckets, y="outstanding", y_label="₹ outstanding", x_label="Age bucket")
    st.subheader("Customer reliability (explainable)")
    st.dataframe(
        result.reliability.sort_values("reliability")[["customer", "reliability", "why"]],
        hide_index=True, width="stretch",
        column_config={"reliability": st.column_config.ProgressColumn(
            "Reliability (0–1)", min_value=0.0, max_value=1.0, format="%.2f"),
            "why": "How it was calculated"},
    )


def data_quality_tab(result: LedgerAnalysis) -> None:
    """Quarantined rows and matching notes."""
    st.subheader("Rows that need fixing")
    if result.rejected.empty:
        st.success("Every row was valid.")
    else:
        st.warning(f"{len(result.rejected)} row(s) were set aside. Everything else was processed.")
        st.dataframe(result.rejected, hide_index=True, width="stretch")
        st.download_button("Download rows to fix (CSV)", to_safe_csv(result.rejected),
                           file_name="rows_to_fix.csv", mime="text/csv")
    if result.notes:
        st.subheader("Payment-matching notes")
        for note in result.notes:
            st.markdown(f"- {note}")
    with st.expander("Expected CSV format"):
        st.markdown(
            "Required columns: `txn_type` (invoice/payment), `invoice_id`, `customer`, `date`, "
            "`amount`. Optional: `txn_id` (payment reference), `credit_days` (default 30), "
            "`disputed` (yes/no). Dates may be DD-MM-YYYY, DD/MM/YYYY or YYYY-MM-DD; "
            "amounts may include ₹ and commas. A payment with a blank `invoice_id` is "
            "applied to the oldest open bill."
        )


def main() -> None:
    st.title("📒 Udhaar Recovery Desk")
    st.write("Know **who to call today**, protect the **45-day MSME payment window**, and "
             "**stop risky credit** before it happens — from your existing credit ledger.")
    data, as_of, msme, shop, base_limit = sidebar()
    if data is None:
        st.info("Upload your ledger CSV in the sidebar, or switch to the sample ledger.")
        return
    try:
        result = run_analysis(data, as_of, msme)
    except (LedgerSchemaError, ValueError) as exc:
        st.error(f"We couldn't use this file: {exc}")
        return

    headline(result)
    tabs = st.tabs(["📞 Call today", "⏱️ 45-day watch", "🛡️ Credit check",
                    "💰 Cash flow & what-if", "📊 Ageing & reliability", "🧾 Data quality"])
    with tabs[0]:
        call_today_tab(result, shop, msme)
    with tabs[1]:
        msmed_tab(result)
    with tabs[2]:
        credit_tab(result, base_limit)
    with tabs[3]:
        cashflow_tab(result)
    with tabs[4]:
        ageing_tab(result)
    with tabs[5]:
        data_quality_tab(result)
    st.caption("Decision support only — not legal or financial advice. Your data stays in "
               "this session and is not stored.")


main()
