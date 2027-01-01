"""A tiny stand-in for Amazon SQS over HTTP: just the four calls we make. Used by the tests, and handy
for running everything on a laptop without Docker:

    python tests/fake_sqs.py 9324
"""

import json
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class Store:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.messages: list[dict[str, Any]] = []
        self.made = str(int(time.time()))


def handler(store: Store) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            q = json.loads(self.rfile.read(int(self.headers["content-length"])))
            out = getattr(self, self.headers["x-amz-target"].split(".")[1])(q)
            body = json.dumps(out).encode()
            self.send_response(200)
            self.send_header("content-type", "application/x-amz-json-1.0")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def GetQueueAttributes(self, q: dict[str, Any]) -> dict[str, Any]:
            return {"Attributes": {"CreatedTimestamp": store.made}}

        def SendMessageBatch(self, q: dict[str, Any]) -> dict[str, Any]:
            return {"Successful": [{"Id": e["Id"], **self.SendMessage(e)} for e in q["Entries"]], "Failed": []}

        def SendMessage(self, q: dict[str, Any]) -> dict[str, Any]:
            import hashlib

            mid = str(uuid.uuid4())
            with store.lock:
                store.messages.append(
                    {
                        "id": mid,
                        "body": q["MessageBody"],
                        "at": time.time() + q.get("DelaySeconds", 0),
                        "n": 0,
                        "r": "",
                    }
                )
            return {"MessageId": mid, "MD5OfMessageBody": hashlib.md5(q["MessageBody"].encode()).hexdigest()}  # noqa: S324

        def ReceiveMessage(self, q: dict[str, Any]) -> dict[str, Any]:
            end, out = time.time() + q.get("WaitTimeSeconds", 0), []
            while not out:
                with store.lock:
                    for m in [m for m in store.messages if m["at"] <= time.time()][
                        : q.get("MaxNumberOfMessages", 1)
                    ]:
                        m |= {"at": time.time() + q["VisibilityTimeout"], "n": m["n"] + 1, "r": str(uuid.uuid4())}
                        out.append(
                            {
                                "MessageId": m["id"],
                                "ReceiptHandle": m["r"],
                                "Body": m["body"],
                                "Attributes": {"ApproximateReceiveCount": str(m["n"])},
                            }
                        )
                if time.time() >= end:
                    break
                time.sleep(0.05)
            return {"Messages": out} if out else {}

        def DeleteMessage(self, q: dict[str, Any]) -> dict[str, Any]:
            with store.lock:
                store.messages[:] = [m for m in store.messages if m["r"] != q["ReceiptHandle"]]
            return {}

        def ChangeMessageVisibility(self, q: dict[str, Any]) -> dict[str, Any]:
            with store.lock:
                for m in store.messages:
                    if m["r"] == q["ReceiptHandle"]:
                        m["at"] = time.time() + q["VisibilityTimeout"]
            return {}

        def log_message(self, *a: Any) -> None:
            pass

    return Handler


def serve(port: int = 0) -> tuple[ThreadingHTTPServer, Store]:
    store = Store()
    return ThreadingHTTPServer(("127.0.0.1", port), handler(store)), store


if __name__ == "__main__":
    serve(int(sys.argv[1]))[0].serve_forever()
