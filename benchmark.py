"""PixelTrap benchmark: offline rules scoring + optional live model run.

Offline (default, no key needed):
    python3 benchmark.py
Scores the deterministic rules engine against the labelled synthetic
ground truth. This measures the rules, NOT the vision model.

Live (needs a real Nebius Token Factory key with credits):
    NEBIUS_API_KEY=... python3 benchmark.py --live
Sends every synthetic screenshot to Nemotron 3.5 Super VL on Nebius
Token Factory, scores the model's extraction with the same rules, and
records decision accuracy, flag recall, latency and token usage to
benchmark_live.json. Without a key it says so and exits — live numbers
are never invented.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys

from cases import CASES, CLAIM_DATE
from rules import evaluate

ROOT = os.path.dirname(os.path.abspath(__file__))


def score(cases: list[dict], analyses: list[dict]) -> dict:
    traps = [c for c in cases if c["expected_decision"] != "APPROVE"]
    cleans = [c for c in cases if c["expected_decision"] == "APPROVE"]
    by_id = {c["id"]: a for c, a in zip(cases, analyses)}

    exact = sum(1 for c in cases
                if by_id[c["id"]]["decision"] == c["expected_decision"])
    detected = sum(1 for c in traps if by_id[c["id"]]["decision"] != "APPROVE")
    false_pos = sum(1 for c in cleans if by_id[c["id"]]["decision"] != "APPROVE")
    expected_flag_total = sum(len(c["expected_flags"]) for c in cases)
    flag_hits = sum(
        len(set(c["expected_flags"])
            & {f["code"] for f in by_id[c["id"]]["flags"]})
        for c in cases)
    return {
        "cases": len(cases),
        "trap_cases": len(traps),
        "clean_cases": len(cleans),
        "exact_decision_accuracy": round(exact / len(cases), 4) if cases else None,
        "trap_detection_rate": round(detected / len(traps), 4) if traps else None,
        "false_positive_rate": round(false_pos / len(cleans), 4) if cleans else None,
        "expected_flag_recall": (round(flag_hits / expected_flag_total, 4)
                                 if expected_flag_total else None),
    }


def run_offline() -> dict:
    analyses = [evaluate(c["extracted"], claim_date=CLAIM_DATE) for c in CASES]
    print(f"{'case':26} {'expected':9} {'got':9} {'score':>5}  flags")
    for case, analysis in zip(CASES, analyses):
        codes = ",".join(f["code"] for f in analysis["flags"]) or "-"
        mark = "ok " if analysis["decision"] == case["expected_decision"] else "MISS"
        print(f"{case['id']:26} {case['expected_decision']:9} "
              f"{analysis['decision']:9} {analysis['risk_score']:>5}  {codes}  [{mark}]")
    metrics = score(CASES, analyses)
    print("\nOffline rules benchmark (synthetic ground truth — measures the "
          "rules engine, not the vision model):")
    print(json.dumps(metrics, indent=2))
    return metrics


def run_live() -> int:
    api_key = os.environ.get("NEBIUS_API_KEY", "").strip()
    if not api_key:
        print("Live benchmark skipped: NEBIUS_API_KEY is not set. "
              "No live numbers were produced.")
        return 2
    from clients import ApiError, estimate_cost_usd, nebius_audit_image

    analyses, rows = [], []
    for case in CASES:
        image_path = os.path.join(ROOT, case["image"])
        with open(image_path, "rb") as fh:
            data_url = "data:image/png;base64," + base64.b64encode(fh.read()).decode()
        try:
            result = nebius_audit_image(
                data_url, api_key,
                expected_merchant=case["extracted"].get("expected_merchant", ""),
                claim_type=case["extracted"].get("claim_type", "refund"))
        except ApiError as exc:
            print(f"{case['id']}: API error — {exc}")
            return 1
        extracted = dict(result["extracted"])
        # Claim context the model cannot see in the image:
        extracted["expected_merchant"] = case["extracted"].get("expected_merchant")
        extracted["claim_type"] = case["extracted"].get("claim_type")
        if case["extracted"].get("reference_seen_before"):
            extracted["reference_seen_before"] = True  # server-side DB lookup
        analysis = evaluate(extracted, claim_date=CLAIM_DATE)
        analyses.append(analysis)
        rows.append({
            "case": case["id"],
            "expected_decision": case["expected_decision"],
            "decision": analysis["decision"],
            "risk_score": analysis["risk_score"],
            "flags": [f["code"] for f in analysis["flags"]],
            "latency_ms": result["latency_ms"],
            "usage": result["usage"],
            "estimated_cost_usd": estimate_cost_usd(result["usage"]),
            "model": result["model"],
        })
        print(f"{case['id']:26} expected {case['expected_decision']:9} "
              f"got {analysis['decision']:9} {result['latency_ms']:>6} ms "
              f"tokens {result['usage'].get('total_tokens')}")
    metrics = score(CASES, analyses)
    latencies = sorted(r["latency_ms"] for r in rows)
    metrics["median_latency_ms"] = latencies[len(latencies) // 2]
    metrics["total_tokens"] = sum(r["usage"].get("total_tokens") or 0 for r in rows)
    print("\nLive Nebius Token Factory benchmark:")
    print(json.dumps(metrics, indent=2))
    out = os.path.join(ROOT, "benchmark_live.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"metrics": metrics, "rows": rows}, fh, indent=2)
    print(f"wrote {out}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true",
                        help="run against Nebius Token Factory (needs NEBIUS_API_KEY)")
    args = parser.parse_args()
    if args.live:
        return run_live()
    run_offline()
    if not os.environ.get("NEBIUS_API_KEY"):
        print("\nLive benchmark not run: NEBIUS_API_KEY is not set "
              "(use --live with a real key).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
