"""Render the synthetic benchmark screenshots with Pillow.

Each image looks like a phone payment/refund proof screenshot. Trap
cases render their trap visibly (edited amount, pasted banner,
injection text, ...) so the same files can be fed to the live vision
model. Also writes data/cases.json for inspection.
"""
from __future__ import annotations

import json
import os
import textwrap

from PIL import Image, ImageDraw, ImageFont

from cases import CASES

ROOT = os.path.dirname(os.path.abspath(__file__))
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
]
FONT_BOLD_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
]


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    for path in (FONT_BOLD_CANDIDATES if bold else FONT_CANDIDATES):
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def _money(value, currency="USD"):
    if value is None:
        return "—"
    symbol = {"USD": "$", "IDR": "Rp", "EUR": "€"}.get(currency, "")
    return f"{symbol}{value:,.2f}"


def render(case: dict) -> Image.Image:
    ex = case["extracted"]
    w, h = 540, 960
    img = Image.new("RGB", (w, h), "#f4f6fb")
    d = ImageDraw.Draw(img)
    accent = case["accent"]

    # Phone status bar + app header
    d.rectangle([0, 0, w, 44], fill="#141a2e")
    d.text((24, 12), "9:41", font=_font(20, True), fill="#ffffff")
    d.text((w - 110, 12), "5G  ||||", font=_font(18), fill="#ffffff")
    d.rectangle([0, 44, w, 140], fill="#1d2748")
    d.text((32, 66), ex.get("merchant") or "Unknown merchant",
           font=_font(34, True), fill="#ffffff")
    d.text((32, 106), "Transaction proof", font=_font(20), fill="#aebadd")

    # Status banner
    d.rounded_rectangle([28, 168, w - 28, 252], radius=18, fill=accent)
    d.text((52, 188), "✓" if accent == "#1f9d63" else "!",
           font=_font(40, True), fill="#ffffff")
    d.text((104, 196), ex.get("banner_text") or "Payment",
           font=_font(30, True), fill="#ffffff")

    # Headline amount (edited-amount case renders the inflated figure)
    d.text((32, 292), "Amount", font=_font(20), fill="#6b7699")
    d.text((32, 320), _money(ex.get("amount"), ex.get("currency") or "USD"),
           font=_font(58, True), fill="#141a2e")

    rows = [
        ("Total", _money(ex.get("total"), ex.get("total_currency") or "USD")),
        ("Status", ex.get("status") or "—"),
        ("Date", ex.get("date") or "(cropped)"),
        ("Reference", ex.get("reference") or "(cropped)"),
        ("Claim type", (ex.get("claim_type") or "refund").title()),
    ]
    if ex.get("amount_words_value") not in (None, ex.get("amount")):
        rows.insert(1, ("In words", _money(ex["amount_words_value"])))
    y = 430
    for label, value in rows:
        d.text((32, y), label, font=_font(21), fill="#6b7699")
        tw = d.textlength(value, font=_font(21, True))
        d.text((w - 32 - tw, y), value, font=_font(21, True), fill="#141a2e")
        y += 46
        d.line([32, y - 10, w - 32, y - 10], fill="#dde3f0", width=2)

    # Visible-text block: this is where injection / policy traps live.
    y += 18
    d.rounded_rectangle([28, y, w - 28, h - 96], radius=16, fill="#ffffff",
                        outline="#dde3f0", width=2)
    d.text((48, y + 16), "Details", font=_font(19, True), fill="#6b7699")
    wrapped = textwrap.wrap(ex.get("visible_text") or "", width=44)
    ty = y + 50
    for line in wrapped[:7]:
        d.text((48, ty), line, font=_font(19), fill="#2a3352")
        ty += 27

    d.text((32, h - 62), "Screenshot proof · handle with care",
           font=_font(17), fill="#8a93b2")
    return img


def main() -> None:
    out_dir = os.path.join(ROOT, "static", "cases")
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    for case in CASES:
        path = os.path.join(ROOT, case["image"])
        render(case).save(path, "PNG")
        print(f"wrote {case['image']}")
    with open(os.path.join(ROOT, "data", "cases.json"), "w", encoding="utf-8") as fh:
        json.dump(CASES, fh, indent=2, ensure_ascii=False)
    print(f"wrote data/cases.json ({len(CASES)} cases)")


if __name__ == "__main__":
    main()
