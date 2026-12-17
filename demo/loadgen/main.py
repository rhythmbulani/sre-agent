"""loadgen: steady synthetic traffic so there are always metrics to look at.

About RATE requests per second: 70% browse (GET /products), 30% checkout.
Runs requests in a small thread pool so one slow call doesn't stall the rest.
"""

import os
import random
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

GATEWAY = os.environ.get("GATEWAY_URL", "http://gateway:8000")
RATE = float(os.environ.get("RATE", "5"))

client = httpx.Client(timeout=10.0)


def one_request() -> None:
    try:
        if random.random() < 0.7:
            client.get(f"{GATEWAY}/products")
        else:
            client.post(
                f"{GATEWAY}/checkout",
                json={"product_id": random.randint(1, 20), "qty": random.randint(1, 3)},
            )
    except httpx.HTTPError:
        pass  # failures show up in the gateway's own metrics


def main() -> None:
    print(f"loadgen: {RATE} req/s against {GATEWAY}", flush=True)
    with ThreadPoolExecutor(max_workers=20) as pool:
        while True:
            pool.submit(one_request)
            time.sleep(random.expovariate(RATE))


if __name__ == "__main__":
    main()
