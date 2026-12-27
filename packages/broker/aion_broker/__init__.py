"""Shared NATS JetStream consumer loop for AION services.

Publishing needs no helper: `await js.publish(subject, data)`.
"""

import asyncio
import inspect
import logging
from typing import Any, Callable

import nats.errors
from nats.aio.msg import Msg
from nats.js import JetStreamContext

logger = logging.getLogger(__name__)

# Receives the raw message body; may be sync or async. Raising means "failed, retry".
Handler = Callable[[bytes], Any]


async def subscribe(
    js: JetStreamContext,
    subject: str,
    durable: str,
    handler: Handler,
    *,
    batch: int = 10,
    max_deliver: int = 5,
    retry_delay: float = 5.0,
) -> None:
    """Consume `subject` as durable consumer `durable` until the task is cancelled.

    - Replicas passing the same `durable` share the work: each message goes to one of them.
    - Handler returns -> ack. Handler raises -> redelivered after `retry_delay`s;
      after `max_deliver` attempts the message is dropped so a poison message can't loop forever.
    - Keep `batch` x per-message handling time under the consumer's ack_wait (30s default),
      or unacked messages get redelivered while still being processed.
    - The stream must already exist (provisioned by nats-init); otherwise this raises NotFoundError.
    """
    sub = await js.pull_subscribe(subject, durable=durable)
    logger.info(f"Consuming {subject} as durable '{durable}'")
    while True:
        try:
            msgs = await sub.fetch(batch, timeout=1)
        except nats.errors.TimeoutError:
            continue  # nothing new yet
        except Exception as e:  # e.g. reconnecting; keep the consumer alive
            logger.warning(f"Fetch on {subject} failed: {e}; retrying")
            await asyncio.sleep(1)
            continue
        for msg in msgs:
            await _handle(msg, handler, max_deliver, retry_delay)


async def _handle(msg: Msg, handler: Handler, max_deliver: int, retry_delay: float) -> None:
    try:
        result = handler(msg.data)
        if inspect.isawaitable(result):
            await result
    except Exception:
        attempt = msg.metadata.num_delivered
        if attempt >= max_deliver:
            logger.exception(f"Dropping message on {msg.subject} after {attempt} failed attempts")
            await msg.term()
        else:
            logger.exception(
                f"Handler failed on {msg.subject} (attempt {attempt}/{max_deliver}); retry in {retry_delay}s"
            )
            await msg.nak(delay=retry_delay)
        return
    await msg.ack()
