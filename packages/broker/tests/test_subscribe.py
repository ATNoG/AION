"""Integration tests against a real NATS server (JetStream on).

Start one with `docker compose -f Infra/middleware.yaml up -d nats` (or any `nats -js`);
skipped when nothing is listening on NATS_URL.
"""

import asyncio
import os
import uuid

import nats
import pytest

from aion_broker import subscribe

NATS_URL = os.getenv("NATS_URL", "nats://127.0.0.1:4222")


async def _setup():
    try:
        # nats-py retries the initial connect forever, so bound it ourselves
        nc = await asyncio.wait_for(nats.connect(NATS_URL), 2)
    except (asyncio.TimeoutError, OSError):
        pytest.skip(f"no NATS server at {NATS_URL}")
    js = nc.jetstream()
    name = f"TEST_{uuid.uuid4().hex[:8]}"
    subject = f"test.{name}"
    await js.add_stream(name=name, subjects=[subject])
    return nc, js, name, subject


async def _until(cond, timeout=5.0):
    async def wait():
        while not cond():
            await asyncio.sleep(0.05)
    await asyncio.wait_for(wait(), timeout)


def run(coro):
    return asyncio.run(coro)


def test_sync_and_async_handlers_get_body_and_ack():
    async def main():
        nc, js, name, subject = await _setup()
        got = []

        async def async_handler(data: bytes):
            got.append(("async", data))

        tasks = [
            asyncio.create_task(subscribe(js, subject, "sync", lambda d: got.append(("sync", d)))),
            asyncio.create_task(subscribe(js, subject, "async", async_handler)),
        ]
        await js.publish(subject, b"hello")
        await _until(lambda: len(got) == 2)
        assert sorted(got) == [("async", b"hello"), ("sync", b"hello")]  # each durable sees every message

        for durable in ("sync", "async"):
            info = await js.consumer_info(name, durable)
            assert info.num_ack_pending == 0 and info.num_pending == 0  # acked, nothing left
        for t in tasks:
            t.cancel()
        await js.delete_stream(name)
        await nc.close()

    run(main())


def test_failure_is_retried_then_succeeds():
    async def main():
        nc, js, name, subject = await _setup()
        calls = []

        def flaky(data: bytes):
            calls.append(data)
            if len(calls) < 3:
                raise RuntimeError("transient")

        task = asyncio.create_task(subscribe(js, subject, "flaky", flaky, retry_delay=0.1))
        await js.publish(subject, b"m")
        await _until(lambda: len(calls) == 3)
        await asyncio.sleep(0.5)
        assert len(calls) == 3  # acked on 3rd attempt, not delivered again
        task.cancel()
        await js.delete_stream(name)
        await nc.close()

    run(main())


def test_poison_message_dropped_after_max_deliver():
    async def main():
        nc, js, name, subject = await _setup()
        calls = []

        def always_fails(data: bytes):
            calls.append(data)
            raise ValueError("poison")

        task = asyncio.create_task(
            subscribe(js, subject, "poison", always_fails, max_deliver=3, retry_delay=0.1)
        )
        await js.publish(subject, b"bad")
        await js.publish(subject, b"good-after")
        await _until(lambda: calls.count(b"bad") == 3 and b"good-after" in calls)
        await asyncio.sleep(0.6)
        assert calls.count(b"bad") == 3  # terminated, never redelivered again
        task.cancel()
        await js.delete_stream(name)
        await nc.close()

    run(main())


def test_replicas_with_same_durable_share_work():
    async def main():
        nc, js, name, subject = await _setup()
        a, b = [], []
        tasks = [
            asyncio.create_task(subscribe(js, subject, "svc", a.append, batch=1)),
            asyncio.create_task(subscribe(js, subject, "svc", b.append, batch=1)),
        ]
        await asyncio.sleep(0.3)  # both replicas waiting on fetch
        for i in range(40):
            await js.publish(subject, str(i).encode())
        await _until(lambda: len(a) + len(b) == 40)
        await asyncio.sleep(0.3)
        assert len(a) + len(b) == 40  # no duplicates
        assert set(a).isdisjoint(b)
        assert a and b  # both replicas got some
        for t in tasks:
            t.cancel()
        await js.delete_stream(name)
        await nc.close()

    run(main())
