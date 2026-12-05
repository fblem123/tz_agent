"""Fixed-arrival, deterministic API load. Latency includes load-scheduling delay."""
import asyncio
import json
import math
import os
import random
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from time import monotonic, time
from uuid import uuid4

from aiohttp import ClientError, ClientSession, ClientTimeout, TCPConnector

BASE = os.environ.get("PERF_BASE", "http://gateway:8080")
MIX = (("GET", "/api/portfolio", 40), ("GET", "/api/transactions", 25),
       ("GET", "/api/watchlist", 20), ("POST", "/api/transactions", 10),
       ("GET", "/api/access", 5))
TRADING_DATE = datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def stats(values):
    times = sorted(elapsed for _, elapsed in values)
    counts = Counter(status for status, _ in values)
    return {
        "requests": len(times), "errors": len(times) - counts[200],
        "status": dict(counts), "p50_ms": round(times[math.ceil(len(times) * .50) - 1], 2),
        "p95_ms": round(times[math.ceil(len(times) * .95) - 1], 2),
        "p99_ms": round(times[math.ceil(len(times) * .99) - 1], 2),
        "max_ms": round(times[-1], 2),
    }


async def run(client, accounts, rate, seconds):
    choices = [(method, path) for method, path, count in MIX for _ in range(count)]
    random.Random(701).shuffle(choices)
    values = defaultdict(list)
    started = monotonic()
    start_epoch = time()

    async def send(index, arrival):
        method, path = choices[index % len(choices)]
        headers = accounts[index % len(accounts)].copy()
        data = None
        if method == "POST":
            headers["Idempotency-Key"] = str(uuid4())
            data = {"type": "stock", "code": "600000", "action": "buy", "shares": 1, "price": 10,
                    "date": TRADING_DATE, "sync_portfolio": False}
        try:
            async with client.request(method, BASE + path, headers=headers, json=data) as response:
                await response.read()
                status = response.status
        except (TimeoutError, ClientError) as error:
            status = type(error).__name__
        values[f"{method} {path}"].append((status, (monotonic() - arrival) * 1000))

    tasks = []
    for index in range(rate * seconds):
        arrival = started + index / rate
        await asyncio.sleep(max(0, arrival - monotonic()))
        tasks.append(asyncio.create_task(send(index, arrival)))
    await asyncio.gather(*tasks)
    elapsed = max(seconds, monotonic() - started)
    aggregate = stats([item for group in values.values() for item in group])
    return {"target_rps": rate, "seconds": seconds, "elapsed_s": round(elapsed, 3),
            "start_epoch": start_epoch, "end_epoch": time(),
            "completed_rps": round(aggregate["requests"] / elapsed, 2),
            "overall": aggregate, "routes": {path: stats(items) for path, items in sorted(values.items())}}


async def main():
    async with ClientSession(timeout=ClientTimeout(total=5), connector=TCPConnector(limit=100)) as client:
        accounts = []
        for index in range(5):
            async with client.post(BASE + "/fixture/login", headers={"X-Fixture-User": f"fixture-{index}"}) as response:
                assert response.status == 204, response.status
                cookie = response.cookies["tz_workspace_session"].value
            headers = {"Cookie": f"tz_workspace_session={cookie}"}
            async with client.get(BASE + "/api/access", headers=headers) as response:
                assert response.status == 200, response.status
                headers["X-Workspace-Session"] = (await response.json())["workspace_session"]
            accounts.append(headers)
        warm = await run(client, accounts, 10, 10)
        print(json.dumps({"stage": "warmup", **warm}), flush=True)
        for target in map(int, os.environ.get("PERF_RATES", "10,30").split(",")):
            values = await run(client, accounts, target, int(os.environ.get("PERF_SECONDS", "60")))
            print(json.dumps({"stage": "measure", **values}), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
