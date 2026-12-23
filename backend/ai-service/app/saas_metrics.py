"""Explicit daily export. The Core admin session stays on the customer's machine."""
import argparse
import json
import os
from datetime import date
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from app._vendor.llmops_sdk import NoRedirect
from app.saas_traces import configured_sdk


def collect(day, read):
    query = urlencode({"from": day, "to": day})

    def daily(path):
        response = read(path + "?" + query)
        if (response["from"], response["to"]) != (day, day):
            raise ValueError("Unexpected Core date")
        return response

    def features(path, columns):
        return [
            {"feature": row["feature"] or "OTHER", **{k: row[k] for k in columns.split()}}
            for row in daily(path)["features"]
        ]

    security = read("ai-security/overview?" + urlencode({"days": 1, "end": day, "page": 1}))
    daily_security, = security["daily"]
    if daily_security["date"] != day:
        raise ValueError("Unexpected security date")
    protection = security["protection"]
    costs = daily("ai-costs")

    def cost(name, totals, actual=None):
        return {
            "feature": name, "actualUsd": actual,
            **{k: totals[k] for k in ("calls", "inputTokens", "outputTokens", "cachedInputTokens",
                                      "estimatedUsd", "unpricedCalls")},
            "incompleteUsageCalls": totals.get("incompleteUsageCalls", 0),
        }

    return {
        "requests": features("ai-request-metrics", "success accepted clientErrors serverErrors other p50UpperMs p95UpperMs"),
        "jobs": features("ai-request-metrics/jobs", "queued running succeeded failed interrupted unknown"),
        "coverage": features("ai-costs/trace-coverage", "calls linkedCalls"),
        "costs": [cost("total", costs["totals"], costs["actualUsd"])] + [
            cost(f"{group}:{row['key'] or 'OTHER'}:{row['serviceTier'] or 'default'}", row["totals"])
            for group in ("byFeature", "byModel") for row in costs[group]
        ],
        "security": [{
            "feature": "total", "checks": daily_security["checks"], "blocked": daily_security["blocked"],
            "masked": protection["masked"], "nemoChecks": protection["nemoChecks"],
            "presidioChecks": protection["presidioChecks"], "jointChecks": protection.get("jointChecks") or 0,
        }],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("day", type=date.fromisoformat)
    args = parser.parse_args()
    sdk = configured_sdk()
    base = os.environ["GOVBIZ_CORE_URL"].rstrip("/")
    parsed = urlsplit(base)
    if (not sdk or not parsed.hostname or parsed.username is not None or parsed.path or parsed.query or parsed.fragment
            or not (parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}))):
        raise ValueError("Check Core origin and SaaS configuration")
    opener = build_opener(ProxyHandler({}), NoRedirect())

    def read(path):
        request = Request(base + "/api/v1/admin/" + path, headers={"Cookie": os.environ["GOVBIZ_ADMIN_COOKIE"]})
        with opener.open(request, timeout=10) as res:
            return json.load(res)

    day = args.day.isoformat()
    receipt = sdk.daily_metrics(day, collect(day, read))
    if receipt["day"] != day:
        raise ValueError("Unexpected receipt")
    print(day, "일별 집계 전송 완료")


if __name__ == "__main__":
    main()
