from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.requests import Request

from app.core.config import get_settings


def client_address(request: Request) -> str:
    """The address rate limits count against.

    Behind a proxy that reports the client in a header it sets itself
    (Railway's X-Real-IP), that header. Otherwise the connection's address
    as uvicorn reports it. Never the leftmost X-Forwarded-For entry alone:
    uvicorn started with --forwarded-allow-ips '*' takes that one, and the
    client writes it, so each request could claim a new address and never
    be limited."""
    header = get_settings().trusted_client_ip_header
    if header:
        value = request.headers.get(header, "").strip()
        if value:
            return value[:100]
    return get_remote_address(request)


# In-memory storage (slowapi's default) — fine for a single Railway
# replica; would need a shared backend (e.g. Redis) to hold across
# multiple replicas, which this deployment doesn't run yet.
limiter = Limiter(key_func=client_address)
