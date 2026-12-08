"""KhataPulse visual identity: warm ledger-paper theme and small HTML building blocks.

UI only — no business logic. Every value that can come from a user's CSV is passed
through `html.escape` before it is placed in markup.
"""

from __future__ import annotations

from html import escape

import streamlit as st

from src.reminders import format_inr, format_inr_short

CSS = """
<style>
:root { --kp-paper:#FBF9F5; --kp-card:#FFFFFF; --kp-ink:#14171F; --kp-muted:#4B5563;
        --kp-line:#E6E2D8; --kp-red:#9A3412; --kp-amber:#92400E; --kp-green:#166534; }
.stApp { background: var(--kp-paper); }
[data-testid="stMetric"] { background: var(--kp-card); border: 1px solid var(--kp-line);
        border-radius: 12px; padding: 12px 14px; }
[data-testid="stMetricValue"], .kp-num { font-variant-numeric: tabular-nums; }
[data-testid="stMetricLabel"] p { color: var(--kp-muted); }
.stTabs [data-baseweb="tab-list"] { gap: 6px; flex-wrap: wrap; }
.stTabs [data-baseweb="tab"] { border: 1px solid var(--kp-line); border-radius: 999px;
        padding: 6px 14px; background: var(--kp-card); }
.stTabs [aria-selected="true"] { border-color: var(--kp-ink); }
.kp-kicker { color: var(--kp-red); font-weight: 700; letter-spacing: .08em;
        text-transform: uppercase; font-size: .8rem; margin: 0; }
.kp-headline { font-family: Georgia, "Times New Roman", serif; color: var(--kp-ink);
        font-size: 2.3rem; line-height: 1.15; margin: .2rem 0 .4rem; }
.kp-headline em { color: var(--kp-red); }
.kp-sub { color: var(--kp-muted); margin: 0 0 .6rem; }
.kp-card { background: var(--kp-card); border: 1px solid var(--kp-line); border-radius: 14px;
        padding: 14px 16px; height: 100%; }
.kp-card h4 { margin: 0 0 6px; color: var(--kp-ink); font-size: 1rem; }
.kp-parchi { background: #FFFDF6; border: 1px dashed #C9BFA8; border-radius: 10px;
        padding: 10px 12px; font-family: "Courier New", monospace; color: var(--kp-ink); }
.kp-arrow { text-align: center; color: var(--kp-muted); margin: 6px 0; font-size: .9rem; }
.kp-read div { margin: 4px 0; }
.kp-bar { display: flex; height: 12px; border-radius: 999px; overflow: hidden;
        border: 1px solid var(--kp-line); margin: 8px 0 10px; }
.kp-band { display: flex; justify-content: space-between; gap: 8px; padding: 4px 0;
        border-bottom: 1px dotted var(--kp-line); color: var(--kp-ink); }
.kp-band:last-child { border-bottom: none; }
</style>
"""

BAND_COLOURS = {"Safe": "#166534", "Watch": "#B45309", "MSMED breach": "#9A3412"}
WINDOW_TEXT = {
    "Breached": "⛔ 45-day MSMED breach",
    "Approaching": "⚠️ Approaching 45 days",
    "Within": "✅ Within 45 days",
}
TONE_TEXT = {
    "final": "Final notice",
    "firm": "Firm reminder",
    "gentle": "Gentle reminder",
    "none": "No reminder yet",
}


def apply_theme() -> None:
    """Inject the ledger-paper styles once per run."""
    st.markdown(CSS, unsafe_allow_html=True)


def hero_html() -> str:
    """Static headline block (no user data)."""
    return (
        '<p class="kp-kicker">📒 KhataPulse · Udhaar recovery desk</p>'
        '<h1 class="kp-headline">Turn your <em>khata</em> into <em>cash flow</em>.</h1>'
        '<p class="kp-sub">Decide, don\'t just record.</p>'
    )


def reliability_badge(score: float) -> str:
    """Text + icon reliability band for tables (never colour alone)."""
    if score >= 0.75:
        return "🟢 Reliable"
    if score >= 0.5:
        return "🟡 Average"
    return "🔴 Risky"


def meter_html(bands: list[dict[str, object]]) -> str:
    """45-day MSMED meter: proportional bar plus a labelled row per band."""
    segments = "".join(
        f'<div title="{escape(str(b["label"]))}" style="width:{float(b["share"]) * 100:.1f}%;'
        f'background:{BAND_COLOURS[str(b["label"])]}"></div>'
        for b in bands
    )
    rows = "".join(
        f'<div class="kp-band"><span>{b["icon"]} <b>{escape(str(b["label"]))}</b> · {b["span"]}</span>'
        f'<span class="kp-num">{b["bills"]} bill(s) · {format_inr_short(float(b["amount"]))}</span></div>'
        for b in bands
    )
    return (
        '<div class="kp-card"><h4>⏱️ 45-day MSMED meter</h4>'
        f'<div class="kp-bar" role="img" aria-label="Share of open dues by age band">{segments}</div>'
        f"{rows}</div>"
    )


def spotlight_html(entry: dict[str, object] | None) -> str:
    """'Kacchi parchi → KhataPulse reads' card for the #1 customer."""
    if entry is None:
        return '<div class="kp-card"><h4>🧾 Kacchi parchi → KhataPulse reads</h4>Nothing overdue today.</div>'
    name = escape(str(entry["customer"]))
    parchi = (
        f"{name} — ₹{format_inr(round(float(entry['pending'])))} pending, "
        f"{entry['age_days']} days old, {entry['part_payments']} part-payment(s)"
    )
    read = (
        f"<div>📞 Priority <b>#{entry['rank']}</b> on today's call list</div>"
        f"<div>{WINDOW_TEXT.get(str(entry['window']), escape(str(entry['window'])))}</div>"
        f"<div>✉️ {TONE_TEXT.get(str(entry['tone']), '')}</div>"
        f"<div>➡️ {escape(str(entry['next_action']))}</div>"
    )
    return (
        '<div class="kp-card"><h4>🧾 Kacchi parchi → KhataPulse reads</h4>'
        f'<div class="kp-parchi kp-num">{parchi}</div>'
        '<div class="kp-arrow">▼ KhataPulse reads</div>'
        f'<div class="kp-read">{read}</div></div>'
    )
