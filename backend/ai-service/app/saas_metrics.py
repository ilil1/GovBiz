"""Export completed UTC days without sending account or admin credentials to SaaS."""
import argparse
import asyncio
import json
import logging
import os
import time
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from app import saas_delivery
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


logger = logging.getLogger(__name__)


def read_day(day, *, automatic=True):
    base = os.environ["GOVBIZ_CORE_URL"].rstrip("/")
    parsed = urlsplit(base)
    if (not parsed.hostname or parsed.username is not None or parsed.path or parsed.query or parsed.fragment
            or not (parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}))):
        raise ValueError("Check Core origin")
    opener = build_opener(ProxyHandler({}), NoRedirect())
    token = os.getenv("GOVBIZ_METRICS_TOKEN")
    if automatic or token:
        if not token or len(token) < 32:
            raise ValueError("Missing metrics credential")
        request = Request(base + "/internal/v1/llmops/daily?" + urlencode({"day": day}),
                          headers={"Authorization": "Bearer " + token})
        with opener.open(request, timeout=10) as res:
            data = json.load(res)
        sections = {"ai-request-metrics": "requests", "ai-request-metrics/jobs": "jobs",
                    "ai-costs/trace-coverage": "coverage", "ai-costs": "costs", "ai-security/overview": "security"}
        return collect(day, lambda path: data[sections[path.partition("?")[0]]])

    def read(path):
        request = Request(base + "/api/v1/admin/" + path, headers={"Cookie": os.environ["GOVBIZ_ADMIN_COOKIE"]})
        with opener.open(request, timeout=10) as res:
            return json.load(res)

    return collect(day, read)


def send_day(sdk, day, *, automatic=True):
    receipt = sdk.daily_metrics(day, read_day(day, automatic=automatic))
    if receipt.get("day") != day:
        raise ValueError("Unexpected receipt")


def tick(sdk, now):
    # A lease expires on process death. Never advance until a matching receipt.
    target = saas_delivery.destination(sdk)
    yesterday = datetime.fromtimestamp(now, UTC).date() - timedelta(days=1)
    with saas_delivery.database() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("INSERT OR IGNORE INTO daily VALUES(?,?,0,0)", (target, yesterday.isoformat()))
        day, due, attempts = db.execute("SELECT day,due,attempts FROM daily WHERE target=?", (target,)).fetchone()
        if day > yesterday.isoformat() or due > now:
            return 60
        db.execute("UPDATE daily SET due=? WHERE target=?", (now + 120, target))
    try:
        send_day(sdk, day)
    except Exception as error:
        delay = min(3600, 10 * 2 ** min(attempts, 9))
        logger.warning("llmops_daily_retry day=%s delay=%s error=%s", day, delay, type(error).__name__)
        with saas_delivery.database() as db:
            db.execute("UPDATE daily SET due=?, attempts=attempts+1 WHERE target=? AND day=?",
                       (now + delay, target, day))
        return delay
    with saas_delivery.database() as db:
        db.execute("UPDATE daily SET day=?,due=0,attempts=0 WHERE target=? AND day=?",
                   ((date.fromisoformat(day) + timedelta(days=1)).isoformat(), target, day))
    logger.info("llmops_daily_sent day=%s", day)
    return 1


async def schedule(sdk):
    while True:
        try:
            await asyncio.to_thread(saas_delivery.initialize)
            delay = await asyncio.to_thread(tick, sdk, time.time())
        except Exception as exc:
            logger.warning("llmops_daily_storage_failed error=%s", type(exc).__name__)
            delay = 60
        await asyncio.sleep(delay)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("day", type=date.fromisoformat)
    args = parser.parse_args()
    sdk = configured_sdk()
    if not sdk:
        raise ValueError("Check SaaS configuration")
    day = args.day.isoformat()
    send_day(sdk, day, automatic=False)
    print(day, "일별 집계 전송 완료")


if __name__ == "__main__":
    main()
