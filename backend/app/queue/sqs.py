"""The queue: Amazon SQS on AWS, ElasticMQ (which speaks the same language) on a laptop."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Protocol

from app.settings import Settings

VISIBILITY_S = 60  # a message a worker took comes back after this long, unless the worker keeps extending it


@dataclass(frozen=True)
class Message:
    body: str
    receipt: str
    attempts: int


MANY = 10  # the most that SQS takes in one call


class Queue(Protocol):
    async def send(self, messages: list[tuple[str, int]]) -> list[str | None]:
        """Up to MANY of (body, seconds to wait). For each: None, or why it was not taken."""
        ...

    async def receive(self, limit: int, wait_s: int) -> list[Message]: ...
    async def delete(self, m: Message) -> None: ...
    async def hide(self, m: Message, seconds: int) -> None: ...
    async def born(self) -> str:
        """When this queue was made. ElasticMQ keeps everything in memory, so after a restart it is another one, and empty."""
        ...


class SqsQueue:
    def __init__(self, st: Settings, client: Any = None) -> None:
        if client is None:
            import boto3

            client = boto3.client("sqs", region_name=st.aws_region, endpoint_url=st.queue_endpoint_url)
        self._sqs, self._url = client, st.queue_url

    async def _call(self, name: str, **kw: Any) -> Any:
        return await asyncio.to_thread(getattr(self._sqs, name), QueueUrl=self._url, **kw)

    async def send(self, messages: list[tuple[str, int]]) -> list[str | None]:
        entries = [{"Id": str(i), "MessageBody": b, "DelaySeconds": d} for i, (b, d) in enumerate(messages)]
        got = await self._call("send_message_batch", Entries=entries)
        wrong = {f["Id"]: str(f.get("Message") or f.get("Code") or "refused") for f in got.get("Failed", [])}
        return [wrong.get(str(i)) for i in range(len(messages))]

    async def receive(self, limit: int, wait_s: int) -> list[Message]:
        got = await self._call(
            "receive_message",
            MaxNumberOfMessages=min(limit, 10),
            WaitTimeSeconds=wait_s,
            VisibilityTimeout=VISIBILITY_S,
            MessageSystemAttributeNames=["ApproximateReceiveCount"],
        )
        return [
            Message(m["Body"], m["ReceiptHandle"], int(m.get("Attributes", {}).get("ApproximateReceiveCount", 1)))
            for m in got.get("Messages", [])
        ]

    async def delete(self, m: Message) -> None:
        await self._call("delete_message", ReceiptHandle=m.receipt)

    async def hide(self, m: Message, seconds: int) -> None:
        await self._call("change_message_visibility", ReceiptHandle=m.receipt, VisibilityTimeout=seconds)

    async def born(self) -> str:
        got = await self._call("get_queue_attributes", AttributeNames=["CreatedTimestamp"])
        return str(got.get("Attributes", {}).get("CreatedTimestamp", ""))
