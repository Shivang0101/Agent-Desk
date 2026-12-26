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


class Queue(Protocol):
    async def send(self, body: str, delay_s: int = 0) -> None: ...
    async def receive(self, limit: int, wait_s: int) -> list[Message]: ...
    async def delete(self, m: Message) -> None: ...
    async def hide(self, m: Message, seconds: int) -> None: ...


class SqsQueue:
    def __init__(self, st: Settings, client: Any = None) -> None:
        if client is None:
            import boto3

            client = boto3.client("sqs", region_name=st.aws_region, endpoint_url=st.queue_endpoint_url)
        self._sqs, self._url = client, st.queue_url

    async def _call(self, name: str, **kw: Any) -> Any:
        return await asyncio.to_thread(getattr(self._sqs, name), QueueUrl=self._url, **kw)

    async def send(self, body: str, delay_s: int = 0) -> None:
        await self._call("send_message", MessageBody=body, DelaySeconds=delay_s)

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
