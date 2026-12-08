"""Reminder drafts in English, Hindi and Marathi, with optional Gemini polish.

The template is always the source of truth. AI wording is used only when an API
key is configured AND the polished text still contains the exact amount and
invoice number; otherwise the template is returned unchanged.
"""

from __future__ import annotations

import os
import re
from urllib.parse import quote

import requests

LANGUAGES = {"English": "en", "हिन्दी (Hindi)": "hi", "मराठी (Marathi)": "mr"}
_MAX_TEXT = 60

TEMPLATES: dict[str, dict[str, str]] = {
    "en": {
        "gentle": (
            "Hello {customer}, this is a friendly reminder from {shop}. ₹{amount} is "
            "pending across {count} bill(s), oldest {oldest}. Please pay at your "
            "convenience. Thank you!"
        ),
        "firm": (
            "Dear {customer}, payment of ₹{amount} is overdue by {days} days "
            "(oldest bill {oldest}). Please clear it within 3 days or share a payment "
            "date. — {shop}"
        ),
        "final": (
            "Dear {customer}, this is a final notice. ₹{amount} (oldest bill {oldest}) "
            "has crossed the 45-day payment limit{act}. Please pay within 7 days, "
            "failing which further credit will be stopped. — {shop}"
        ),
        "act": (
            " under Section 15 of the MSMED Act, 2006; delayed amounts attract "
            "compound interest under Section 16"
        ),
    },
    "hi": {
        "gentle": (
            "नमस्ते {customer} जी, {shop} की ओर से याद दिलाना है कि ₹{amount} की राशि "
            "({count} बिल, सबसे पुराना {oldest}) बकाया है। कृपया सुविधा अनुसार भुगतान "
            "करें। धन्यवाद!"
        ),
        "firm": (
            "{customer} जी, ₹{amount} का भुगतान {days} दिनों से बकाया है (सबसे पुराना "
            "बिल {oldest})। कृपया 3 दिनों में भुगतान करें या भुगतान की तारीख बताएं। — {shop}"
        ),
        "final": (
            "{customer} जी, यह अंतिम सूचना है। ₹{amount} (सबसे पुराना बिल {oldest}) का "
            "भुगतान 45 दिनों की सीमा पार कर चुका है{act}। कृपया 7 दिनों में भुगतान करें, "
            "अन्यथा आगे उधार बंद कर दिया जाएगा। — {shop}"
        ),
        "act": " (MSMED अधिनियम, 2006 की धारा 15 के अनुसार)",
    },
    "mr": {
        "gentle": (
            "नमस्कार {customer}, {shop} कडून आठवण: ₹{amount} रक्कम ({count} बिले, सर्वात "
            "जुने {oldest}) थकीत आहे. कृपया सोयीनुसार भरणा करावा. धन्यवाद!"
        ),
        "firm": (
            "{customer}, ₹{amount} चा भरणा {days} दिवसांपासून थकीत आहे (सर्वात जुने बिल "
            "{oldest}). कृपया 3 दिवसांत भरणा करावा किंवा भरण्याची तारीख कळवावी. — {shop}"
        ),
        "final": (
            "{customer}, ही अंतिम सूचना आहे. ₹{amount} (सर्वात जुने बिल {oldest}) चा "
            "भरणा 45 दिवसांची मर्यादा ओलांडून गेला आहे{act}. कृपया 7 दिवसांत भरणा "
            "करावा, अन्यथा पुढील उधारी बंद केली जाईल. — {shop}"
        ),
        "act": " (MSMED कायदा, 2006, कलम 15 नुसार)",
    },
}


def format_inr(amount: float) -> str:
    """Indian digit grouping: 1234567.5 -> '12,34,567.50'; whole rupees drop paise."""
    value = round(abs(float(amount)), 2)
    whole = int(value)
    paise = int(round((value - whole) * 100))
    if paise == 100:
        whole, paise = whole + 1, 0
    digits = str(whole)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        head = re.sub(r"(\d)(?=(\d{2})+$)", r"\1,", head)
        digits = f"{head},{tail}"
    text = f"{digits}.{paise:02d}" if paise else digits
    return f"-{text}" if amount < 0 else text


def format_inr_short(amount: float) -> str:
    """Compact rupees for headline metrics: 1043450 -> '₹10.43 L', 2.5e7 -> '₹2.50 Cr'."""
    value = float(amount)
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value >= 1e7:
        return f"{sign}₹{value / 1e7:.2f} Cr"
    if value >= 1e5:
        return f"{sign}₹{value / 1e5:.2f} L"
    return f"{sign}₹{format_inr(round(value))}"


def clean_text(value: str, max_len: int = _MAX_TEXT) -> str:
    """Strip control characters and braces (no template injection) and cap length."""
    text = re.sub(r"[\x00-\x1f\x7f{}]", "", str(value))
    return re.sub(r"\s+", " ", text).strip()[:max_len]


def build_reminder(
    *,
    customer: str,
    amount: float,
    invoice_count: int,
    oldest_invoice: str,
    days_overdue: int,
    tone: str,
    lang: str,
    shop: str,
    msme_registered: bool,
) -> str:
    """Deterministic reminder text for the chosen tone and language."""
    if lang not in TEMPLATES:
        raise ValueError(f"Unsupported language: {lang}")
    templates = TEMPLATES[lang]
    key = tone if tone in ("gentle", "firm", "final") else "gentle"
    return templates[key].format(
        customer=clean_text(customer),
        shop=clean_text(shop) or "your supplier",
        amount=format_inr(amount),
        count=int(invoice_count),
        oldest=clean_text(oldest_invoice, 40),
        days=max(int(days_overdue), 0),
        act=templates["act"] if msme_registered else "",
    )


def whatsapp_link(message: str, phone: str = "") -> str:
    """wa.me link that opens WhatsApp with the message typed in; the owner still presses Send.

    With a valid 10-digit Indian mobile the customer's chat opens directly; otherwise
    WhatsApp asks which contact to send it to.
    """
    target = f"91{phone}" if re.fullmatch(r"[6-9]\d{9}", phone or "") else ""
    return f"https://wa.me/{target}?text={quote(message, safe='')}"


def gemini_configured() -> bool:
    """True when a Gemini key is available in the environment."""
    return bool(os.getenv("GEMINI_API_KEY", "").strip())


def polish_with_gemini(text: str, must_keep: list[str], timeout: float = 10.0) -> tuple[str, str]:
    """Return (message, note). Falls back to `text` on any problem."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return text, "Template used (no AI key configured)."
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    prompt = (
        "Rewrite this payment reminder from an Indian small business so it sounds "
        "polite and natural. Keep the SAME language. Keep every amount, invoice "
        "number, name and number of days exactly as written. Do not add facts, "
        "threats or links. Max 80 words. Reply with the message only.\n\n" + text
    )
    try:
        response = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=timeout,
        )
        response.raise_for_status()
        polished = response.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
    except (requests.RequestException, KeyError, IndexError, TypeError, ValueError):
        return text, "AI polish unavailable right now — template used."
    if not polished or len(polished) > 1000 or not all(tok in polished for tok in must_keep):
        return text, "AI changed key facts, so the safe template was kept."
    return polished, "Polished with Gemini (facts verified)."
