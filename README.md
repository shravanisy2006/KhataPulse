# 📒 KhataPulse — Udhaar Recovery Desk

[![CI](https://github.com/shravanisy2006/KhataPulse/actions/workflows/ci.yml/badge.svg)](https://github.com/shravanisy2006/KhataPulse/actions/workflows/ci.yml)

**Live app:** https://khatapulse.streamlit.app
**Vertical:** Industries (business analytics · workflow automation · intelligent decision-making)
**Hackathon:** Build Smarter Ecosystems (Hack2skill)

> **Decide, don't just record.** Bookkeeping apps remember who owes you; KhataPulse tells you
> who to call first, whose credit to pause, and which bills are about to cross the 45-day limit.

KhataPulse turns a small business's messy credit ledger into a daily action plan.
It shows **who to call today**, **which bills are approaching or past the 45-day MSME payment
limit**, **whether to give a customer more credit**, and **how much cash will come in over the
next 30 days**.

### What KhataPulse refuses to do
- **Never sends a message by itself.** WhatsApp opens with the text ready; the owner presses Send.
- **Never lets AI change a fact.** Polished text is used only if the exact ₹ amount and invoice number survive.
- **Never cites the MSMED Act where it doesn't apply.** Only for Udyam-registered sellers, and only past 45 days.
- **Never guesses at broken data.** Bad rows are set aside with a plain reason, never silently "fixed".
- **Never stores your ledger.** Everything is processed in your session and discarded.
- **Never scores without showing why.** Every rank, score and credit verdict comes with its reason.

---

## 1. Problem identified

Indian small shops, wholesalers and MSME suppliers routinely sell on credit (*udhaar*). Dues are
tracked in a notebook or a spreadsheet and followed up from memory, so:

- large or old dues slip through while the owner chases whoever they happen to remember;
- the same unreliable buyers keep getting fresh credit, which increases the risk;
- the owner has no idea how much cash will actually arrive this month;
- for **business-to-business** credit, the **MSMED Act, 2006 (Section 15)** says buyers must
  pay Udyam-registered micro and small suppliers within the agreed period, which can never be
  more than **45 days**. Small sellers rarely track this window, so they lose their strongest
  legal leverage. (The Act does not cover credit given to households; for those customers the
  app still prioritises and reminds, but never cites the Act.)

Late payments tie up working capital: the owner has stock, rent and salaries to pay but their
money sits with customers.

## 2. Target audience & persona

**Persona: Ramesh, 46, runs a hardware and electricals wholesale shop in Pune.**
He has about 40 regular trade customers on credit and records every bill and payment in a spreadsheet
(or exports it from his billing app). He spends evenings flipping through it, isn't sure who
to call first, and gives credit based on personal relationships rather than payment history.

Also for: kirana and medical wholesalers, small manufacturers and job-work units, caterers
and suppliers. Anyone who sells on credit and is chasing receivables.

**Why current workarounds fail:** notebooks and spreadsheets store data but don't *decide*
anything. Accounting software is expensive and complex, isn't built around "who do I call
today?", and doesn't warn about the 45-day window or stop risky credit before it is given.

**Why not Khatabook or Vyapar?** Those apps are excellent *records*: they store udhaar and send
a reminder when you tap a customer. KhataPulse is a *decision layer* that works on top of any
such export:

| Question the owner has | Bookkeeping apps | KhataPulse |
|---|---|---|
| Who should I call **first** today? | You scroll and guess | Ranked queue with "why #1" |
| Should I give this buyer **more credit**? | No guidance | STOP / CAUTION / OK before the sale |
| Which bills cross the **45-day MSME limit** this week? | Not tracked | 45-day watch and plan alert |
| How much cash comes in **next month**? | Not forecast | 30-day forecast + what-if |
| How harsh should this reminder be? | One generic message | Tone chosen from lateness and history, in EN/HI/MR |

## 3. Proposed solution

A Streamlit web app. You upload your existing ledger as a CSV (or try the built-in sample) and get:

| Feature | What it does |
|---|---|
| 🗒️ **Today's plan** | A short numbered list at the top: who to call first and the money that targets, bills crossing 45 days this week, customers to stop giving credit, disputes to resolve. |
| 🧾 **Resilient ingestion** | Accepts messy real-world CSVs: ₹ symbols, commas, mixed date formats, different header names. Bad rows are **quarantined with a plain-language reason** instead of crashing the app. |
| 📞 **Call Today queue** | Ranks customers by a transparent priority score, shows **"Why #N"** for each, and recommends a reminder tone and the next follow-up step. |
| 💬 **One-click WhatsApp** | Opens WhatsApp with the reminder already typed in (straight to the customer's chat if a phone number is in the ledger). The owner reviews and presses Send — nothing is sent automatically. |
| ✍️ **Reminder drafts** | Ready-to-send messages in **English, हिन्दी and मराठी**. Optional AI polish (Gemini) is fact-checked; if it fails, the app uses the template. |
| ⏱️ **45-day MSMED watch** | Shows every open bill that is *approaching* (day 38–45) or has *breached* (day 45+) the window, with days left or days past. |
| 🛡️ **Stop-credit guardrail** | Before a new credit sale it checks exposure against a reliability-adjusted limit and returns **STOP / CAUTION / OK**, with reasons. |
| 💰 **30-day cash flow + what-if** | Expected inflow per week, plus sliders showing how much extra cash firmer follow-ups would unlock. |
| 📊 **Explainable reliability** | Every customer's score comes with a "how it was calculated" line. |

## 4. Approach & logic

All rules live in `src/config.py`. All decisions are deterministic and unit-tested.

### 4.1 Data schema (one CSV, one row per transaction)

| Column | Required | Example | Notes |
|---|---|---|---|
| `txn_type` | ✅ | `invoice` / `payment` | Also accepts `bill`, `sale`, `receipt`, `paid`… |
| `invoice_id` | ✅ for invoices | `INV-0012` | Blank on a payment means "apply to the oldest bills" |
| `customer` | ✅ | `Patil Hardware` | Matched case-insensitively |
| `date` | ✅ | `05-11-2026`, `2026-11-05`, `05 Nov 2026` | Day-first is assumed for ambiguous dates |
| `amount` | ✅ | `₹1,20,000`, `Rs. 500`, `4500.50` | Must be > 0 |
| `txn_id` | optional | `UPI4512` | A repeated payment reference is rejected as a double entry |
| `credit_days` | optional | `30` | Agreed credit period, 0–180, default 30 |
| `disputed` | optional | `yes` / `no` | Disputed bills are not chased or forecast |
| `phone` | optional | `+91 98765 43210` | Indian mobile for one-click WhatsApp; `Mobile`/`WhatsApp` headers also accepted |

Common header spellings (`Bill No`, `Party`, `Amt`, `Type`…) are mapped automatically.

### 4.2 Validation → quarantine
Each row gets the **first** reason it fails: unknown type, missing customer or invoice id,
non-numeric / zero / negative / unrealistic amount, unparseable, future or pre-2000 date, bad
`credit_days` or `disputed`, duplicate `invoice_id` (first one is kept), duplicate payment
reference, payment pointing to an unknown invoice, a different customer, or dated before its
invoice. File-level checks: empty file, non-UTF-8, more than 5 MB, more than 50,000 rows,
missing required columns.

### 4.3 Payment matching (per customer, in date order)
1. A payment that names an invoice goes to that invoice first.
2. Any **over-payment**, and payments that name no invoice, go **FIFO to the oldest-due open
   bills** dated on or before the payment. Over-payments are noted.
3. Credit still left over is adjusted against later bills; anything remaining is shown as an
   **advance**.

### 4.4 Ageing & the 45-day window
- `age = as_of − invoice_date` → buckets **0–30, 31–45, 46–90, 90+**
- `due_date = invoice_date + credit_days`; `days_overdue = as_of − due_date`
- MSMED status: **Approaching** if 38 ≤ age ≤ 45, **Breached** if age > 45

### 4.4b Follow-up lifecycle (one stage per bill, first match wins)
`Settled` → `Disputed — on hold` → `MSMED breach` (age > 45) → `Overdue` → `Part-paid` → `Not yet due`.
Computed with one vectorised `np.select` in `src/ledger.py` and shown in the 45-day watch.

### 4.5 Customer reliability score (0–1)
```
raw   = 0.60 × (1 − min(avg_days_late, 90) / 90)
      + 0.25 × (1 − part_paid_ratio)
      + 0.15 × (1 − disputed_ratio)
score = (n × raw + 2 × 0.5) / (n + 2)      # Bayesian shrinkage toward neutral 0.5
```
`n` counts bills that carry evidence (settled, or open and already overdue). A customer with
little history stays near 0.5 rather than being judged on one bill.

### 4.6 Priority, tone and cadence
```
priority = outstanding × max(days_overdue, 0) × max(1 − reliability, 0.05)
```
- Not-yet-due → priority 0. The 0.05 floor keeps a large, very late bill from a usually
  reliable buyer on the list. Disputed amounts are excluded.

| Tone | Rule |
|---|---|
| — none | nothing overdue |
| 🙂 gentle | overdue ≤ 15 days and reliability ≥ 0.4 |
| ❗ firm | overdue > 15 days **or** reliability < 0.4 |
| ⛔ final | oldest open bill is more than 45 days old (cites the MSMED Act only if the seller is Udyam-registered) |

Cadence examples: *gentle → follow up in 7 days*; *firm → call within 2 days, remind every
5 days*; *final and older than 60 days → final notice, pause credit, consider MSME Samadhaan*.

### 4.7 Stop-credit guardrail
```
limit    = standard_limit × (0.25 + 1.25 × reliability)     # 0.25× to 1.5×
exposure = open dues (incl. disputed) + proposed order
```
**STOP** if any dues are older than 90 days, more than 60 days overdue, or exposure > limit.
**CAUTION** if exposure > 80% of the limit, reliability < 0.4, or anything is already overdue.
Otherwise **OK**. New customers get the neutral score of 0.5.

### 4.8 30-day cash flow & what-if
```
expected_date   = max(tomorrow, due_date + customer's average days late)
probability     = reliability × age_factor   (0–30: 1.0, 31–45: 0.9, 46–90: 0.7, 90+: 0.4)
expected_amount = balance × probability       (only if expected_date ≤ as_of + 30)
what-if         = Σ max(expected_amount, balance × recovery%)  for 31–45 and 45+ bills
```
The scenario can never be lower than the baseline.

### 4.9 Why rules, not a trained model?
A small shop has a few hundred invoices, too few to train a reliable model, and an owner
must be able to see *why* the app told them to stop someone's credit. So every decision is a
transparent, tunable rule (weights in `src/config.py`) with Bayesian shrinkage for customers
with thin history. Each decision is shown with its reason. A learned payment-date model is
listed under future scope for when enough history exists.

### 4.10 Responsible AI
AI is **optional**. The deterministic template is always the source of truth. Gemini only
rewords the message. The app accepts its output only if the exact ₹ amount and invoice number
are still present; otherwise it keeps the template. Network errors and timeouts (10 s) also
fall back to the template.

## 5. Technology stack

| Layer | Choice | Why |
|---|---|---|
| UI | **Streamlit** | Fast, accessible web UI in pure Python; free public hosting |
| Logic | **pandas, NumPy** | Vectorised validation, ageing and aggregation |
| AI (optional) | **Gemini REST API** via `requests` | No heavy SDK; key read from the environment only |
| Tests | **pytest** + Streamlit `AppTest` | Unit tests plus headless UI tests |
| Hosting | **Streamlit Community Cloud** | Public URL from a GitHub repo |

## 6. Project structure

```
KhataPulse/
├── app.py                     # Streamlit UI only (no business logic)
├── ui_style.py                # theme CSS + small HTML cards (all user text escaped)
├── src/
│   ├── config.py              # every threshold and weight in one place
│   ├── ingest.py              # CSV reading, normalisation, validation, quarantine
│   ├── ledger.py              # payment matching, balances, ageing, 45-day window
│   ├── scoring.py             # reliability, priority, tone, cadence, credit guardrail
│   ├── cashflow.py            # 30-day forecast and what-if simulator
│   ├── insights.py            # Today's plan: prioritised, plain-language actions
│   ├── reminders.py           # EN/HI/MR templates, ₹ formatting, safe Gemini polish
│   ├── exporting.py           # CSV export with formula-injection protection
│   └── pipeline.py            # end-to-end orchestration
├── tests/                     # 111 pytest tests (unit + end-to-end + UI + data generator)
├── data/sample_ledger.csv     # fictional, deliberately messy demo ledger
├── scripts/generate_sample_data.py   # deterministic, tested demo-data generator
├── .streamlit/config.toml     # 5 MB upload cap, theme, telemetry off
├── ruff.toml                  # lint, type-hint and format rules
├── .github/workflows/ci.yml   # runs ruff + all tests on every push
├── requirements.txt / requirements-dev.txt
├── .env.example               # optional GEMINI_API_KEY (never commit .env)
└── README.md
```

### Requirement-to-module mapping

| Requirement | Where it lives | Tested in |
|---|---|---|
| Messy CSV import, schema + type validation, quarantine | `src/ingest.py` | `tests/test_ingest.py` |
| Payment matching, ageing buckets, 45-day MSMED window | `src/ledger.py` | `tests/test_ledger.py` |
| Reliability score, priority, tone, cadence, stop-credit guardrail | `src/scoring.py` | `tests/test_scoring.py` |
| 30-day cash-flow forecast and what-if simulator | `src/cashflow.py` | `tests/test_cashflow_reminders_export.py` |
| English / Hindi / Marathi reminders, optional Gemini polish with fallback | `src/reminders.py` | `tests/test_cashflow_reminders_export.py` |
| Formula-injection-safe CSV export | `src/exporting.py` | `tests/test_cashflow_reminders_export.py` |
| Today's plan (prioritised actions) | `src/insights.py` | `tests/test_pipeline_app.py` |
| One-click WhatsApp link (URL-encoded, validated number) | `src/reminders.py` | `tests/test_cashflow_reminders_export.py` |
| End-to-end orchestration | `src/pipeline.py` | `tests/test_pipeline_app.py` |
| Follow-up lifecycle stage per bill | `src/ledger.py` | `tests/test_pipeline_app.py` |
| 45-day MSMED meter, #1-customer spotlight | `src/insights.py` | `tests/test_pipeline_app.py` |
| Ledger-paper theme, HTML-escaped cards, reliability badges | `ui_style.py` | `tests/test_pipeline_app.py` |
| Dashboard UI (tabs, labels, help text, offline notice) | `app.py` | `tests/test_pipeline_app.py` (Streamlit `AppTest`) |
| Deterministic demo data | `scripts/generate_sample_data.py` | `tests/test_sample_data.py` |

## 7. How it works (usage)

1. Open the live app. The **sample ledger** loads automatically (dated relative to 8 Dec 2026).
2. Or choose **Upload my CSV** and upload your own ledger (download the template from the sidebar).
3. Set your shop name, the "as of" date, whether you are Udyam-registered, and your standard credit limit.
4. Read **Today's plan** at the top. It tells you what to do first.
5. Use the tabs: **Call today → 45-day watch → Credit check → Cash flow & what-if → Ageing &
   reliability → Data quality**.
6. Press **💬 Open in WhatsApp** (or copy the reminder for SMS). Download the call list or the
   rows that need fixing as CSV.

## 8. Running locally

```bash
git clone https://github.com/<your-username>/KhataPulse.git
cd KhataPulse
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
streamlit run app.py            # opens http://localhost:8501
python -m pytest                # 111 tests, no network needed (Gemini calls are mocked)
ruff check .                    # lint + type-hint rules (config in ruff.toml)
ruff format --check .           # formatting
```
**Environment variables (all optional):**

| Variable | Purpose | Default |
|---|---|---|
| `GEMINI_API_KEY` | Enables "Polish wording with AI" | not set: **offline template mode** |
| `GEMINI_MODEL` | Gemini model name | `gemini-2.5-flash` |

Without a key the app runs completely offline and shows an "Offline template mode" notice.
With a key, polished text is used only if the exact ₹ amount and invoice number survive.
Missing keys, HTTP errors (including 429 rate limits), timeouts (10 s) and altered facts all
fall back to the template.

### Deploying (Streamlit Community Cloud)
1. Push this repo (public, single `main` branch) to GitHub.
2. On share.streamlit.io choose **Create app → from GitHub**, pick the repo, branch `main`,
   file `app.py`, and Python 3.12 or 3.13 under *Advanced settings*.
3. (Optional) In *Advanced settings → Secrets* add `GEMINI_API_KEY = "..."`. Streamlit
   exposes top-level secrets as environment variables.
4. Deploy, open the public URL and test it.

## 9. Security & quality measures
- No secrets in code. The key is read with `os.getenv`, and `.env` and `secrets.toml` are git-ignored.
- Uploads are capped at 5 MB (server and code), 50,000 rows, and must be UTF-8. Every field is validated.
- Exported CSVs neutralise cells starting with `=`, `+`, `-`, `@`, tab or CR (formula injection).
- User text is stripped of control characters and `{}` before it goes into messages (template injection).
- Data is processed in memory for the session only. Nothing is stored.
- Scoring, tone, next action and lifecycle are vectorised (`np.where` / `np.select`); the only
  loop is payment allocation, which is sequential by nature (each payment changes the balances
  the next one sees).
- CSV exports go through `try_safe_csv`; if a table cannot be exported the UI shows a message
  instead of crashing.
- Pure, cached (`st.cache_data`) logic, kept separate from the UI. Lint-clean (ruff), type-hinted, with docstrings.
- Small, single-purpose functions (none longer than ~35 lines), and every shipped feature, including the demo-data generator, is covered by tests.

## 10. Accessibility
Every input, selector, slider and download button has a visible label **and** `help=` tooltip
text (checked by a headless `AppTest`). Fallback states are announced in plain language
(offline template mode, rows set aside, demo rows that are deliberately broken). Statuses are shown with **text + icon**, never colour alone (⛔ Breached, ⚠️ Approaching, ✅ Within;
STOP / CAUTION / OK). Every control is labelled, all controls are standard keyboard-operable
Streamlit widgets, the layout is responsive, and the theme is high-contrast and light.

## 11. Assumptions
- The 45-day window is counted from the **invoice date** (a proxy for the date of acceptance).
- Ambiguous dates such as `03/04/2026` are read **day-first** (Indian convention).
- The MSMED Act applies only when the seller is a registered micro/small enterprise. The app
  asks the user and cites the Act only if it applies.
- A payment with no invoice id is applied FIFO to the oldest-due bill.
- Scores, weights and limits are sensible defaults that the business can tune in `src/config.py`.

## 12. Limitations
- CSV input only. There's no direct integration with Tally or billing apps yet, and no data is saved between sessions.
- WhatsApp opens with the reminder ready, but the owner presses Send. Nothing is sent automatically (deliberately, so the owner stays in control).
- The forecast is rule-based, not a trained model. It is explainable but simple.
- Decision support only. **Not legal or financial advice.**

## 13. Future scope
WhatsApp Business API sending, a Tally/Vyapar import, per-customer custom limits, a learned
payment-date model once enough history exists, and multi-user login.

---
KhataPulse was built solo for *Build Smarter Ecosystems* — Industries vertical. All sample businesses are fictional.
