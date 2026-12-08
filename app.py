"""KhataPulse (Udhaar Recovery Desk) — Streamlit UI.

All business logic lives in `src/`; this file only collects inputs and renders.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st

from src import config
from src.cashflow import simulate_recovery, weekly_inflows
from src.exporting import try_safe_csv
from src.ingest import LedgerSchemaError
from src.insights import msmed_meter, spotlight
from src.pipeline import LedgerAnalysis, analyse_ledger
from src.reminders import (
    LANGUAGES,
    build_reminder,
    clean_text,
    format_inr,
    format_inr_short,
    gemini_configured,
    polish_with_gemini,
    whatsapp_link,
)
from src.scoring import CreditDecision, check_credit, explain_priority
from ui_style import apply_theme, hero_html, meter_html, reliability_badge, spotlight_html

SAMPLE_PATH = Path(__file__).parent / "data" / "sample_ledger.csv"
STATUS_LABEL = {"Breached": "⛔ Breached", "Approaching": "⚠️ Approaching", "Within": "✅ Within"}
TONE_LABEL = {"none": "— Not due", "gentle": "🙂 Gentle", "firm": "❗ Firm", "final": "⛔ Final notice"}
MONEY = st.column_config.NumberColumn(format="₹ %.0f")

st.set_page_config(page_title="KhataPulse — Udhaar Recovery Desk", page_icon="📒", layout="wide")


# Bump when LedgerAnalysis gains or changes fields, so a redeploy never serves stale cached results.
CACHE_VERSION = 3


@st.cache_data(show_spinner="Reading your ledger…", max_entries=8)
def run_analysis(data: bytes, as_of: date, msme_registered: bool, version: int) -> LedgerAnalysis:
    """Cached wrapper so widget changes don't recompute the whole ledger.

    `version` is part of the cache key only; see CACHE_VERSION.
    """
    del version
    return analyse_ledger(data, as_of, msme_registered)


@dataclass(frozen=True)
class Inputs:
    """Everything the user chose in the sidebar."""

    data: bytes | None
    is_sample: bool
    as_of: date
    msme: bool
    shop: str
    base_limit: float


UPLOAD = "Upload my CSV"


def ledger_source() -> tuple[bytes | None, bool, date, str]:
    """Sample or uploaded ledger; returns (bytes, is_sample, default as-of date, source)."""
    st.sidebar.header("1. Your ledger")
    source = st.sidebar.radio(
        "Data source",
        ["Sample ledger (demo)", UPLOAD],
        help="Try the demo ledger first, or upload your own CSV exported from Excel or billing software.",
    )
    data: bytes | None = None
    if source == UPLOAD:
        upload = st.sidebar.file_uploader(
            "Ledger CSV (max 5 MB)",
            type=["csv"],
            help="One row per invoice or payment. Download the template below to see the columns.",
        )
        data = upload.getvalue() if upload else None
        default_day = date.today()
    else:
        data = SAMPLE_PATH.read_bytes()
        default_day = config.SAMPLE_REFERENCE_DATE
    st.sidebar.download_button(
        "Download CSV template (sample)",
        SAMPLE_PATH.read_bytes(),
        file_name="khatapulse_template.csv",
        mime="text/csv",
        help="A sample ledger showing every supported column and format.",
    )
    return data, source != UPLOAD, default_day, source


def settings(default_day: date, source: str) -> tuple[date, str, bool, float]:
    """As-of date, shop name, MSME status and standard credit limit."""
    st.sidebar.header("2. Settings")
    as_of = st.sidebar.date_input(
        "Calculate dues as of",
        value=default_day,
        key=f"asof-{source}",
        help="Ageing, overdue days and the 45-day window are counted up to this date.",
    )
    shop = clean_text(
        st.sidebar.text_input(
            "Your shop name", value="My Shop", max_chars=60, help="Used to sign reminder messages."
        )
    )
    msme = st.sidebar.checkbox(
        "I am a Udyam-registered micro/small enterprise",
        value=True,
        help="If ticked, final notices cite the 45-day rule of the MSMED Act, 2006.",
    )
    base_limit = st.sidebar.number_input(
        "Standard credit limit per customer (₹)",
        min_value=1000,
        max_value=10_000_000,
        value=100_000,
        step=5000,
        help="Base limit before adjusting for each customer's reliability (0.25× to 1.5×).",
    )
    return as_of, shop, msme, float(base_limit)


def sidebar() -> Inputs:
    """Collect all user inputs."""
    data, is_sample, default_day, source = ledger_source()
    as_of, shop, msme, base_limit = settings(default_day, source)
    return Inputs(data, is_sample, as_of, msme, shop, base_limit)


def headline(result: LedgerAnalysis) -> None:
    """Top-line KPIs."""
    status = result.status
    open_inv = status[status["is_open"]]
    overdue = open_inv[open_inv["days_overdue"] > 0]["balance"].sum()
    breached = open_inv[open_inv["msmed_status"] == "Breached"]["balance"].sum()
    cols = st.columns(4)
    cols[0].metric(
        "Total outstanding",
        format_inr_short(open_inv["balance"].sum()),
        help=f"₹{format_inr(open_inv['balance'].sum())}",
    )
    cols[1].metric("Overdue", format_inr_short(overdue), help=f"₹{format_inr(overdue)}")
    cols[2].metric("Past 45 days", format_inr_short(breached), help=f"₹{format_inr(breached)}")
    expected = round(result.forecast["expected_amount"].sum())
    cols[3].metric("Expected in 30 days", format_inr_short(expected), help=f"₹{format_inr(expected)}")


QUEUE_COLUMN_CONFIG = {
    "rank": "#",
    "customer": "Customer",
    "outstanding": st.column_config.NumberColumn("Due", format="₹ %.0f"),
    "days_overdue": "Days overdue",
    "reliability_band": "Reliability",
    "window": "45-day window",
    "next_action": "Next action",
}


def safe_download(label: str, frame: pd.DataFrame, file_name: str, help_text: str) -> None:
    """Formula-injection-safe CSV download; a failed export shows a message instead of crashing."""
    payload = try_safe_csv(frame)
    if payload is None:
        st.error(f"Could not prepare {file_name}. The table is still shown above.")
        return
    st.download_button(label, payload, file_name=file_name, mime="text/csv", help=help_text)


def render_queue_table(queue: pd.DataFrame) -> None:
    """Ranked call list with readable labels and a safe CSV download."""
    top = queue["priority"].max()
    queue["priority_index"] = (queue["priority"] / top * 100).round(0) if top > 0 else 0
    queue["window"] = queue["msmed_status"].map(STATUS_LABEL)
    queue["tone_label"] = queue["tone"].map(TONE_LABEL)
    queue["reliability_band"] = queue["reliability"].map(reliability_badge)
    shown = queue[list(QUEUE_COLUMN_CONFIG)].assign(days_overdue=queue["days_overdue"].clip(lower=0))
    st.dataframe(shown, hide_index=True, width="stretch", column_config=QUEUE_COLUMN_CONFIG)
    safe_download(
        "Download call list (CSV)",
        queue.drop(columns=["window", "tone_label", "reliability_band"]),
        "call_today.csv",
        "Spreadsheet-safe CSV of today's ranked call list.",
    )


def reminder_for(row: pd.Series, language: str, shop: str, msme: bool) -> str:
    """Template reminder, replaced by a fact-checked AI version if the user asked for one."""
    message = build_reminder(
        customer=row["customer"],
        amount=row["outstanding"],
        invoice_count=row["invoice_count"],
        oldest_invoice=row["oldest_invoice"],
        days_overdue=row["days_overdue"],
        tone=row["tone"],
        lang=LANGUAGES[language],
        shop=shop,
        msme_registered=msme,
    )
    key = f"polished::{row['customer']}::{language}::{row['tone']}::{shop}::{msme}"
    if st.button(
        "✨ Polish wording with AI",
        disabled=not gemini_configured(),
        help="Needs GEMINI_API_KEY. Facts are verified; otherwise the template is kept.",
    ):
        must_keep = [f"₹{format_inr(row['outstanding'])}", str(row["oldest_invoice"])]
        st.session_state[key] = polish_with_gemini(message, must_keep)
    if key in st.session_state:
        message, note = st.session_state[key]
        st.caption(note)
    elif not gemini_configured():
        st.caption("ℹ️ Offline template mode: no AI key is set, so verified templates are used.")
    return message


def render_reminder_drafter(queue: pd.DataFrame, shop: str, msme: bool) -> None:
    """Pick a customer and language, then show a copy-ready reminder."""
    st.subheader("Draft a reminder")
    chase = queue[queue["outstanding"] > 0]
    if chase.empty:
        st.info("Only disputed amounts are open — resolve disputes first.")
        return
    left, right = st.columns(2)
    customer = left.selectbox(
        "Customer", chase["customer"].tolist(), help="Customers with dues, highest priority first."
    )
    language = right.selectbox(
        "Language", list(LANGUAGES), help="Reminder language: English, Hindi or Marathi."
    )
    row = chase[chase["customer"] == customer].iloc[0]
    message = reminder_for(row, language, shop, msme)
    st.markdown(f"**Tone:** {TONE_LABEL[row['tone']]} · **Next action:** {row['next_action']}")
    st.caption(
        f"Why #{row['rank']}: "
        + explain_priority(row["outstanding"], row["days_overdue"], row["reliability"])
    )
    st.code(message, language=None, wrap_lines=True)
    render_send_options(message, str(row.get("phone", "")))


def render_send_options(message: str, phone: str) -> None:
    """Open WhatsApp with the reminder typed in; the owner reviews it and presses Send."""
    target = f"{row_label(phone)}" if phone else "choose the contact in WhatsApp"
    st.link_button(
        "💬 Open in WhatsApp",
        whatsapp_link(message, phone),
        help="Opens WhatsApp with this reminder typed in. Nothing is sent until you press Send.",
    )
    st.caption(f"Sends to: {target}. Or use the copy icon on the message box for SMS.")


def row_label(phone: str) -> str:
    """Masked number so the full phone is not displayed on screen."""
    return f"+91 ••••••{phone[-4:]}"


def render_overview(result: LedgerAnalysis) -> None:
    """Today's plan (what to do) beside the 45-day meter (how exposed you are)."""
    left, right = st.columns([3, 2])
    with left, st.container(border=True):
        st.subheader("Today's plan")
        st.markdown("\n".join(f"{i}. {line}" for i, line in enumerate(result.plan, start=1)))
    right.markdown(meter_html(msmed_meter(result.status)), unsafe_allow_html=True)


def call_today_tab(result: LedgerAnalysis, shop: str, msme: bool) -> None:
    """Ranked queue plus reminder drafting."""
    st.subheader("📞 Aaj ka call list — who to call today")
    st.caption(
        "Ranked by ₹ due × days overdue × risk. Disputed bills are excluded; full detail is in the CSV."
    )
    if result.queue.empty:
        st.success("No dues outstanding. 🎉")
        return
    queue = result.queue.copy()
    render_queue_table(queue)
    with st.expander("🧾 How KhataPulse read your #1 customer", expanded=False):
        st.markdown(spotlight_html(spotlight(result.queue, result.status)), unsafe_allow_html=True)
    render_reminder_drafter(queue, shop, msme)


WATCH_COLUMNS = [
    "window",
    "days_info",
    "lifecycle",
    "customer",
    "invoice_id",
    "invoice_date",
    "balance",
    "age_days",
    "disputed",
]


def msmed_tab(result: LedgerAnalysis) -> None:
    """Invoices approaching or past the 45-day limit."""
    st.subheader("45-day MSMED watch")
    st.caption(
        f"Approaching = day {config.MSMED_WARNING_START_DAY}–{config.MSMED_LIMIT_DAYS} "
        f"since invoice; Breached = more than {config.MSMED_LIMIT_DAYS} days."
    )
    watch = result.status[result.status["msmed_status"].isin(["Approaching", "Breached"])].copy()
    if watch.empty:
        st.success("No open invoice is near the 45-day limit.")
        return
    watch["window"] = watch["msmed_status"].map(STATUS_LABEL)
    left = watch["msmed_days_left"]
    watch["days_info"] = np.where(
        left >= 0, left.astype(str) + " day(s) left", (-left).astype(str) + " day(s) past limit"
    )
    watch = watch.sort_values("msmed_days_left")
    st.dataframe(
        watch[WATCH_COLUMNS],
        hide_index=True,
        width="stretch",
        column_config={
            "window": "Status",
            "days_info": "Days left / past",
            "lifecycle": "Follow-up stage",
            "invoice_date": st.column_config.DateColumn("Invoice date", format="DD-MM-YYYY"),
            "balance": MONEY,
            "age_days": "Age (days)",
        },
    )


NEW_CUSTOMER = "➕ New customer"


def credit_form(names: list[str]) -> tuple[str | None, float]:
    """Ask for the customer and order amount; returns (customer, amount) once submitted."""
    with st.form("credit_check"):
        choice = st.selectbox(
            "Customer", names + [NEW_CUSTOMER], help="Pick an existing customer or choose New customer."
        )
        new_name = st.text_input(
            "New customer name (only if new)", max_chars=60, help="Leave blank for existing customers."
        )
        amount = st.number_input(
            "New credit order amount (₹)",
            min_value=1.0,
            max_value=float(config.MAX_AMOUNT),
            value=25000.0,
            step=1000.0,
            help="Value of the new sale you are about to give on credit.",
        )
        if not st.form_submit_button("Check credit"):
            return None, amount
    return (clean_text(new_name) if choice == NEW_CUSTOMER else choice), amount


def show_credit_decision(decision: CreditDecision, customer: str) -> None:
    """Verdict banner (text, not colour alone), key numbers and reasons."""
    show = {"STOP CREDIT": st.error, "CAUTION": st.warning, "OK TO EXTEND": st.success}
    show[decision.verdict](f"**{decision.verdict}** for {customer}")
    cols = st.columns(3)
    cols[0].metric("Credit limit", f"₹{format_inr(decision.credit_limit)}")
    cols[1].metric("Exposure after order", f"₹{format_inr(decision.exposure)}")
    cols[2].metric("Reliability", f"{decision.reliability:.2f}")
    for reason in decision.reasons:
        st.markdown(f"- {reason}")


def credit_tab(result: LedgerAnalysis, base_limit: float) -> None:
    """Stop-credit guardrail for a proposed new credit sale."""
    st.subheader("Should I give more credit?")
    st.caption("Limit = standard limit × (0.25 + 1.25 × reliability). Exposure = open dues + new order.")
    customer, amount = credit_form(sorted(result.reliability["customer"].tolist()))
    if customer is None:
        return
    if not customer:
        st.error("Please enter the new customer's name.")
        return
    try:
        decision = check_credit(customer, amount, base_limit, result.queue, result.reliability)
    except ValueError as exc:
        st.error(str(exc))
        return
    show_credit_decision(decision, customer)


def render_forecast(result: LedgerAnalysis) -> None:
    """Expected inflow per week for the next 30 days."""
    st.subheader("Expected cash in the next 30 days")
    st.caption(
        "Expected = balance × reliability × age factor, landing on due date + the "
        "customer's usual delay. Disputed bills are not counted."
    )
    weekly = weekly_inflows(result.forecast)
    if weekly.empty:
        st.info("No collections expected in the next 30 days.")
    else:
        st.bar_chart(weekly, y="expected_inflow", y_label="₹ expected", x_label="Week")
        st.dataframe(
            weekly,
            width="stretch",
            column_config={
                "expected_inflow": st.column_config.NumberColumn("Expected inflow", format="₹ %.0f")
            },
        )


def render_what_if(result: LedgerAnalysis) -> None:
    """Sliders showing how much extra cash firmer follow-ups unlock."""
    st.subheader("What if I follow up harder?")
    left, right = st.columns(2)
    pct_mid = left.slider(
        "Recover this % of 31–45 day dues",
        0,
        100,
        50,
        step=5,
        help="Share of 31–45 day dues you expect to collect with firmer follow-ups.",
    )
    pct_old = right.slider(
        "Recover this % of dues older than 45 days",
        0,
        100,
        30,
        step=5,
        help="Share of dues older than 45 days you expect to collect with final notices.",
    )
    sim = simulate_recovery(result.forecast, pct_mid, pct_old)
    cols = st.columns(3)
    cols[0].metric("Baseline (30 days)", f"₹{format_inr(round(sim.baseline))}")
    cols[1].metric(
        "With follow-ups",
        f"₹{format_inr(round(sim.scenario))}",
        delta=f"₹{format_inr(round(sim.uplift))} more",
    )
    cols[2].metric("Extra cash unlocked", f"₹{format_inr(round(sim.uplift))}")


def cashflow_tab(result: LedgerAnalysis) -> None:
    """30-day forecast and what-if simulator."""
    render_forecast(result)
    render_what_if(result)


def ageing_tab(result: LedgerAnalysis) -> None:
    """Bucket totals and the reliability table with reasons."""
    st.subheader("Ageing of open dues (days since invoice)")
    open_inv = result.status[result.status["is_open"]]
    buckets = (
        open_inv.groupby("bucket")["balance"]
        .sum()
        .reindex(list(config.AGE_BUCKETS), fill_value=0.0)
        .rename("outstanding")
        .to_frame()
    )
    st.bar_chart(buckets, y="outstanding", y_label="₹ outstanding", x_label="Age bucket")
    st.subheader("Customer reliability (explainable)")
    st.dataframe(
        result.reliability.sort_values("reliability")[["customer", "reliability", "why"]],
        hide_index=True,
        width="stretch",
        column_config={
            "reliability": st.column_config.ProgressColumn(
                "Reliability (0–1)", min_value=0.0, max_value=1.0, format="%.2f"
            ),
            "why": "How it was calculated",
        },
    )


REJECTED_LABELS = {"source_row": "Row #", "reason": "What to fix"}


def data_quality_tab(result: LedgerAnalysis, is_sample: bool) -> None:
    """Quarantined rows and matching notes."""
    st.subheader("Rows that need fixing")
    if result.rejected.empty:
        st.success("Every row was valid.")
    else:
        st.warning(f"{len(result.rejected)} row(s) were set aside. Everything else was processed.")
        if is_sample:
            st.info("The demo ledger contains deliberately broken rows to show how validation works.")
        st.dataframe(result.rejected, hide_index=True, width="stretch", column_config=REJECTED_LABELS)
        safe_download(
            "Download rows to fix (CSV)",
            result.rejected,
            "rows_to_fix.csv",
            "Fix these rows in your spreadsheet and upload again.",
        )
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


TAB_NAMES = [
    "📞 Aaj ka call list",
    "⏱️ 45-day watch",
    "🛡️ Credit check",
    "💰 Cash flow & what-if",
    "📊 Ageing & reliability",
    "🧾 Data quality",
]


def render_tabs(result: LedgerAnalysis, inputs: Inputs) -> None:
    """One tab per job the owner does with the ledger."""
    calls, watch, credit, cash, ageing, quality = st.tabs(TAB_NAMES)
    with calls:
        call_today_tab(result, inputs.shop, inputs.msme)
    with watch:
        msmed_tab(result)
    with credit:
        credit_tab(result, inputs.base_limit)
    with cash:
        cashflow_tab(result)
    with ageing:
        ageing_tab(result)
    with quality:
        data_quality_tab(result, inputs.is_sample)


def main() -> None:
    apply_theme()
    st.markdown(hero_html(), unsafe_allow_html=True)
    inputs = sidebar()
    if inputs.data is None:
        st.info("Upload your ledger CSV in the sidebar, or switch to the sample ledger.")
        return
    try:
        result = run_analysis(inputs.data, inputs.as_of, inputs.msme, CACHE_VERSION)
    except (LedgerSchemaError, ValueError) as exc:
        st.error(f"We couldn't use this file: {exc}")
        return

    headline(result)
    render_overview(result)
    render_tabs(result, inputs)
    st.caption(
        "Decision support only — not legal or financial advice. Your data stays in "
        "this session and is not stored."
    )


main()
