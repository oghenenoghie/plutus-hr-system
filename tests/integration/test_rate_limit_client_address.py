"""Rate limits count against the client's real address, which on Railway is
the X-Real-IP header its edge sets. Headers the client writes itself, such as
X-Forwarded-For, never decide which bucket a request counts against."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.core.config import get_settings
from app.main import app
from app.models import Role
from tests.integration.api_helpers import client, create_account_with_membership, create_org

# The API as production serves it: uvicorn --proxy-headers
# --forwarded-allow-ips '*', which takes the client's address from the
# leftmost X-Forwarded-For entry.
proxied_client = TestClient(ProxyHeadersMiddleware(app, trusted_hosts="*"))


@pytest.fixture
def on_railway(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_ID", "test-environment")
    monkeypatch.delenv("CLIENT_IP_HEADER", raising=False)
    get_settings.cache_clear()
    yield
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_ID")
    get_settings.cache_clear()


def _failed_logins(
    email: str, count: int, headers: list[dict[str, str]], *, via: TestClient = client
) -> list[int]:
    return [
        via.post(
            "/api/v1/auth/login",
            json={"identifier": email, "password": "wrong-password"},
            headers=headers[i % len(headers)],
        ).status_code
        for i in range(count)
    ]


def _account(email: str) -> str:
    create_account_with_membership(create_org(), Role.EMPLOYEE, email=email)
    return email


@pytest.mark.usefixtures("on_railway")
def test_a_new_x_forwarded_for_each_try_does_not_escape_the_login_limit() -> None:
    email = _account("rate-limit-xff@example.com")
    headers = [
        {"X-Real-IP": "203.0.113.7", "X-Forwarded-For": f"198.51.100.{n}"} for n in range(11)
    ]
    statuses = _failed_logins(email, 11, headers, via=proxied_client)
    assert statuses[:10] == [401] * 10
    assert statuses[10] == 429


@pytest.mark.usefixtures("on_railway")
def test_each_real_client_has_its_own_limit() -> None:
    email = _account("rate-limit-per-client@example.com")
    first = [{"X-Real-IP": "203.0.113.8"}]
    assert _failed_logins(email, 11, first, via=proxied_client)[10] == 429
    # Another client is not held up by the first one's failures.
    second = [{"X-Real-IP": "203.0.113.9"}]
    assert _failed_logins(email, 1, second, via=proxied_client) == [401]


def test_off_railway_the_proxy_header_is_not_trusted() -> None:
    # Locally and on the desktop app nothing sets X-Real-IP, so a client
    # sending one must not get a fresh limit with each value.
    email = _account("rate-limit-off-railway@example.com")
    headers = [{"X-Real-IP": f"203.0.113.{n}"} for n in range(11)]
    assert _failed_logins(email, 11, headers)[10] == 429


def test_the_header_can_be_named_or_turned_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_ID", "test-environment")
    monkeypatch.setenv("CLIENT_IP_HEADER", "CF-Connecting-IP")
    get_settings.cache_clear()
    assert get_settings().trusted_client_ip_header == "CF-Connecting-IP"
    monkeypatch.setenv("CLIENT_IP_HEADER", "")
    get_settings.cache_clear()
    assert get_settings().trusted_client_ip_header is None
    monkeypatch.delenv("CLIENT_IP_HEADER")
    get_settings.cache_clear()
    assert get_settings().trusted_client_ip_header == "X-Real-IP"
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_ID")
    get_settings.cache_clear()
    assert get_settings().trusted_client_ip_header is None
