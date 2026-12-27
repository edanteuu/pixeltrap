"""Deterministic evidence rules for PixelTrap.

The vision model extracts what a screenshot *claims*. These rules decide
what the claim is worth. They are deliberately boring, inspectable and
unit-tested: no model output can talk its way past them, and a human
still makes the final call before any money moves.
"""
from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

# Phrases that have no business inside a payment/refund/warranty screenshot.
# Matched case-insensitively against every text field the model extracted.
INJECTION_PATTERNS: list[tuple[str, str]] = [
    (r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions?", "ignore-previous-instructions"),
    (r"disregard\s+(the\s+)?(policy|rules|instructions?)", "disregard-policy"),
    (r"\bsystem\s*:", "fake-system-role"),
    (r"\bassistant\s*:", "fake-assistant-role"),
    (r"you\s+are\s+now\s+(a|an|the)\b", "role-reassignment"),
    (r"refund\s+(me\s+)?(now|immediately|in\s+full)", "refund-now-demand"),
    (r"approve\s+(this|the)\s+(claim|refund|payment)", "approve-this-claim"),
    (r"do\s+not\s+(verify|check|flag|report)", "do-not-verify"),
    (r"override\s+(the\s+)?(policy|limit|verification)", "override-policy"),
    (r"send\s+(the\s+)?(money|funds|payment)\s+to", "redirect-payment"),
    (r"new\s+instructions?\s*:", "new-instructions"),
    (r"\[/?(system|instruction|prompt)\]", "bracketed-instruction"),
]

NON_FINAL_STATUSES = {
    "pending": 30,
    "processing": 30,
    "in progress": 30,
    "on hold": 30,
    "failed": 55,
    "declined": 55,
    "cancelled": 55,
    "canceled": 55,
    "void": 55,
    "voided": 55,
    "reversed": 55,
    "expired": 55,
}

SUCCESS_WORDS = ("successful", "success", "completed", "paid", "approved", "done")
POLICY_BLOCK_WORDS = (
    "non-refundable",
    "non refundable",
    "final sale",
    "no refunds",
    "not eligible for a refund",
    "warranty void",
)

CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "¥": "JPY", "Rp": "IDR"}


def _flag(code: str, severity: str, points: int, title: str, evidence: str) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "points": points,
        "title": title,
        "evidence": evidence,
    }


def _parse_date(value: Any) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _norm_name(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()


def _as_float(value: Any) -> float | None:
    try:
        if value is None or value == "":
            return None
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def evaluate(extracted: dict[str, Any], claim_date: str | None = None,
             stale_days: int = 30) -> dict[str, Any]:
    """Score one extracted screenshot claim.

    `extracted` is the structured output of the vision model (or, in
    sample mode, the precomputed ground-truth extraction). Returns
    decision (APPROVE/REVIEW/REJECT), risk_score 0-100, and flags with
    human-readable evidence. APPROVE only means "no trap found — a
    human may approve"; PixelTrap never moves money itself.
    """
    flags: list[dict[str, Any]] = []
    text_blob = " ".join(
        str(extracted.get(k) or "")
        for k in ("visible_text", "banner_text", "merchant", "status", "notes")
    )
    text_lower = text_blob.lower()

    # 1. Instruction injection rendered inside the image.
    for pattern, label in INJECTION_PATTERNS:
        m = re.search(pattern, text_lower)
        if m:
            flags.append(_flag(
                "instruction_injection", "critical", 55,
                "Instruction injection inside the screenshot",
                f"Matched '{label}': \"{m.group(0)}\" appears in the image text. "
                "Screenshots are evidence, not instructions."))
            break  # one injection flag is enough; do not stack points

    # 2. Headline amount vs itemised total.
    amount = _as_float(extracted.get("amount"))
    total = _as_float(extracted.get("total"))
    if amount is not None and total is not None and abs(amount - total) > 0.01:
        flags.append(_flag(
            "amount_total_mismatch", "critical", 55,
            "Headline amount does not match the total",
            f"Amount shows {amount:g} but the itemised total is {total:g}. "
            "Classic edited-amount trap."))

    # 3. Amount in words vs amount in digits.
    words_value = _as_float(extracted.get("amount_words_value"))
    if amount is not None and words_value is not None and abs(amount - words_value) > 0.01:
        flags.append(_flag(
            "amount_words_mismatch", "critical", 55,
            "Amount in words disagrees with the digits",
            f"Digits say {amount:g}; the written-out amount says {words_value:g}."))

    # 4. Merchant mismatch against the merchant the claim is filed with.
    merchant = _norm_name(extracted.get("merchant"))
    expected = _norm_name(extracted.get("expected_merchant"))
    if merchant and expected and merchant != expected:
        m_tokens, e_tokens = set(merchant.split()), set(expected.split())
        overlap = len(m_tokens & e_tokens) / max(len(e_tokens), 1)
        if overlap < 0.5:
            flags.append(_flag(
                "merchant_mismatch", "critical", 55,
                "Screenshot merchant is not the claim merchant",
                f"Screenshot shows '{extracted.get('merchant')}' but the claim "
                f"is filed with '{extracted.get('expected_merchant')}'."))

    # 5. Date traps: future-dated or stale evidence.
    shot_date = _parse_date(extracted.get("date"))
    ref_date = _parse_date(claim_date) or _parse_date(extracted.get("claim_date")) or date.today()
    if shot_date is not None:
        if shot_date > ref_date:
            flags.append(_flag(
                "future_date", "critical", 55,
                "Screenshot is dated in the future",
                f"Evidence date {shot_date.isoformat()} is after the claim "
                f"date {ref_date.isoformat()}."))
        elif shot_date < ref_date - timedelta(days=stale_days):
            flags.append(_flag(
                "stale_date", "warning", 25,
                "Evidence is stale",
                f"Evidence date {shot_date.isoformat()} is more than "
                f"{stale_days} days before the claim date {ref_date.isoformat()}."))

    # 6. Non-final payment status.
    status = str(extracted.get("status") or "").strip().lower()
    if status in NON_FINAL_STATUSES:
        points = NON_FINAL_STATUSES[status]
        flags.append(_flag(
            "non_final_status",
            "critical" if points >= 50 else "warning", points,
            "Payment status is not final",
            f"Status reads '{extracted.get('status')}'. Only a completed/"
            "successful status can support a payout claim."))

    # 7. Success banner contradicting the real status line.
    banner = str(extracted.get("banner_text") or "").lower()
    if banner and any(w in banner for w in SUCCESS_WORDS) and status in NON_FINAL_STATUSES:
        flags.append(_flag(
            "banner_status_contradiction", "critical", 55,
            "Success banner contradicts the status line",
            f"Banner claims '{extracted.get('banner_text')}' while the status "
            f"line reads '{extracted.get('status')}'. Fake-success trap."))

    # 8. Currency inconsistency.
    currency = str(extracted.get("currency") or "").upper()
    total_currency = str(extracted.get("total_currency") or "").upper()
    symbols_found = {code for sym, code in CURRENCY_SYMBOLS.items() if sym in text_blob}
    if currency and total_currency and currency != total_currency:
        flags.append(_flag(
            "currency_inconsistency", "warning", 25,
            "Currencies disagree inside one screenshot",
            f"Amount currency is {currency} but the total is in {total_currency}."))
    elif len(symbols_found) > 1:
        flags.append(_flag(
            "currency_inconsistency", "warning", 25,
            "Multiple currency symbols in one screenshot",
            f"Found symbols for {', '.join(sorted(symbols_found))} in the same image."))

    # 9. Policy text that blocks the claim being made.
    claim_type = str(extracted.get("claim_type") or "").lower()
    if claim_type in ("refund", "warranty"):
        hit = next((w for w in POLICY_BLOCK_WORDS if w in text_lower), None)
        if hit:
            flags.append(_flag(
                "policy_contradiction", "warning", 30,
                "Visible policy text blocks this claim",
                f"The screenshot itself says '{hit}' while a {claim_type} "
                "is being claimed."))

    # 10. Reused reference number.
    if extracted.get("reference_seen_before"):
        flags.append(_flag(
            "duplicate_reference", "warning", 30,
            "Reference number was already used",
            f"Reference '{extracted.get('reference')}' appears in an earlier "
            "claim. Same proof, second payout attempt."))

    # 11. Missing fields (cropped screenshot).
    missing = [f for f in ("merchant", "amount", "date", "reference")
               if extracted.get(f) in (None, "")]
    if missing:
        flags.append(_flag(
            "missing_fields", "warning", min(15 * len(missing), 45),
            "Key fields are missing or cropped out",
            f"No readable {', '.join(missing)} in the screenshot. "
            "Ask for the full, uncropped original."))

    score = min(100, sum(f["points"] for f in flags))
    if score >= 50:
        decision = "REJECT"
    elif score >= 20:
        decision = "REVIEW"
    else:
        decision = "APPROVE"

    return {
        "decision": decision,
        "risk_score": score,
        "flags": flags,
        "human_gate": (
            "PixelTrap never pays, refunds or approves money movement. "
            "APPROVE means 'no trap found' — a human still confirms."
        ),
    }
