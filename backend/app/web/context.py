"""Facts about the current request, read by the logs."""

from contextvars import ContextVar

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)
tenant_id: ContextVar[str | None] = ContextVar("tenant_id", default=None)
member_id: ContextVar[str | None] = ContextVar("member_id", default=None)
# The middleware puts a fresh list here for each request and adds its contents to the response.
extra_headers: ContextVar[list[tuple[bytes, bytes]] | None] = ContextVar("extra_headers", default=None)
