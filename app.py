"""PixelTrap local server — Python standard library only.

Run:  python3 app.py            (http://127.0.0.1:8765)
      PORT=9000 python3 app.py

Sample mode uses precomputed ground-truth extractions and is labelled
as such. Live mode is bring-your-own-key: keys arrive per request, are
used once for the Nebius Token Factory / Tavily calls, and are never
stored or logged.
"""
from __future__ import annotations

import json
import os
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from cases import CASES, CASE_BY_ID, CLAIM_DATE
from clients import (DEFAULT_MODEL, ApiError, estimate_cost_usd,
                     nebius_audit_image, tavily_verify_merchant)
from rules import evaluate

ROOT = os.path.dirname(os.path.abspath(__file__))
MAX_BODY = 12 * 1024 * 1024  # uploaded screenshot, base64-inflated
DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|jpg|webp);base64,[A-Za-z0-9+/=]+$")


def sample_analysis(case: dict) -> dict:
    started = time.monotonic()
    analysis = evaluate(case["extracted"], claim_date=CLAIM_DATE)
    return {
        "mode": "sample",
        "mode_label": "Sample case — precomputed ground truth, not a live model call",
        "case_id": case["id"],
        "title": case["title"],
        "trap": case["trap"],
        "expected_decision": case["expected_decision"],
        "extracted": {k: v for k, v in case["extracted"].items()
                      if k not in ("expected_merchant", "claim_date")},
        **analysis,
        "latency_ms": int((time.monotonic() - started) * 1000),
        "estimated_cost_usd": 0.0,
        "model": None,
        "tavily": None,
    }


def live_analysis(payload: dict) -> dict:
    image = payload.get("image_data_url") or ""
    nebius_key = (payload.get("nebius_api_key") or "").strip()
    tavily_key = (payload.get("tavily_api_key") or "").strip()
    expected_merchant = (payload.get("expected_merchant") or "").strip()
    claim_type = (payload.get("claim_type") or "refund").strip()
    claim_date = (payload.get("claim_date") or "").strip() or None
    if not DATA_URL_RE.match(image):
        raise ValueError("Upload a PNG, JPEG or WebP screenshot first.")
    if not nebius_key:
        raise ValueError("Live mode needs your Nebius Token Factory API key "
                         "(bring your own key — it is used once and never stored).")

    result = nebius_audit_image(image, nebius_key,
                                expected_merchant=expected_merchant,
                                claim_type=claim_type)
    extracted = dict(result["extracted"])
    extracted["expected_merchant"] = expected_merchant or extracted.get("merchant")
    extracted["claim_type"] = claim_type
    analysis = evaluate(extracted, claim_date=claim_date)

    tavily = None
    merchant = extracted.get("merchant") or expected_merchant
    if tavily_key and merchant:
        try:
            tavily = tavily_verify_merchant(merchant, claim_type, tavily_key)
        except ApiError as exc:
            tavily = {"error": f"Tavily verification failed ({exc.status}): {exc.detail}"}

    return {
        "mode": "live",
        "mode_label": (f"Live — {result['model']} on Nebius Token Factory"
                       + (" + Tavily Search/Extract" if tavily and "error" not in tavily else "")),
        "extracted": {k: v for k, v in extracted.items() if k != "expected_merchant"},
        **analysis,
        "latency_ms": result["latency_ms"],
        "usage": result["usage"],
        "estimated_cost_usd": estimate_cost_usd(result["usage"]),
        "model": result["model"],
        "provider": result["provider"],
        "tavily": tavily,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "PixelTrap/1.0"

    def log_message(self, fmt, *args):  # path only — never bodies or keys
        print(f"{self.command} {urlparse(self.path).path}")

    def _send_json(self, obj: dict, status: int = 200) -> None:
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: str, content_type: str) -> None:
        full = os.path.normpath(os.path.join(ROOT, path))
        if not full.startswith(ROOT) or not os.path.isfile(full):
            self._send_json({"error": "not found"}, 404)
            return
        with open(full, "rb") as fh:
            body = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 (http.server API)
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send_file("static/index.html", "text/html; charset=utf-8")
        elif path == "/api/health":
            self._send_json({"ok": True, "app": "PixelTrap",
                             "default_model": DEFAULT_MODEL,
                             "provider": "Nebius Token Factory",
                             "sample_cases": len(CASES)})
        elif path == "/api/cases":
            self._send_json({"cases": [
                {"id": c["id"], "title": c["title"], "trap": c["trap"],
                 "image": "/" + c["image"],
                 "expected_decision": c["expected_decision"]}
                for c in CASES]})
        elif path.startswith("/api/sample/"):
            case = CASE_BY_ID.get(path.rsplit("/", 1)[-1])
            if case is None:
                self._send_json({"error": "unknown sample case"}, 404)
            else:
                self._send_json(sample_analysis(case))
        elif path.startswith("/static/cases/") and path.endswith(".png"):
            self._send_file(path.lstrip("/"), "image/png")
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self):  # noqa: N802
        path = urlparse(self.path).path
        if path != "/api/analyze":
            self._send_json({"error": "not found"}, 404)
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            self._send_json({"error": "request body missing or too large (max ~9 MB image)"}, 413)
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            self._send_json(live_analysis(payload))
        except ValueError as exc:
            self._send_json({"error": str(exc)}, 400)
        except ApiError as exc:
            self._send_json({"error": f"{exc.service} rejected the call "
                                      f"({exc.status}): {exc.detail}"}, 502)
        except Exception as exc:  # keep the demo alive, hide internals
            self._send_json({"error": f"analysis failed: {type(exc).__name__}"}, 500)


def main() -> None:
    port = int(os.environ.get("PORT", "8765"))
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"PixelTrap running at http://127.0.0.1:{port}  "
          f"(model {DEFAULT_MODEL} via Nebius Token Factory, BYOK live mode)")
    server.serve_forever()


if __name__ == "__main__":
    main()
