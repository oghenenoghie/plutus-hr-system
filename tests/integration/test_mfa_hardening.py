"""MFA enrolment asks for the password, a reset doesn't switch MFA off until
the new authenticator is confirmed, and each login code works once."""

import time
import uuid

from pyotp import TOTP
from sqlalchemy import select

from app.core.db import get_session_factory
from app.models import Account, Role
from tests.integration.api_helpers import (
    DEFAULT_PASSWORD,
    auth_headers,
    client,
    create_account_with_membership,
    create_org,
    login,
)

LOGIN = "/api/v1/auth/login"
SETUP = "/api/v1/auth/totp/setup"
VERIFY = "/api/v1/auth/totp/verify"


def _account(email: str) -> tuple[uuid.UUID, dict[str, str]]:
    account_id = create_account_with_membership(create_org(), Role.ADMIN, email=email)
    return account_id, auth_headers(login(email)["access_token"])


def _fresh_code(secret: str) -> str:
    """A code with at least 3 seconds left in its 30-second window, so the
    request it goes with lands inside it."""
    if 30 - time.time() % 30 < 3:
        time.sleep(30 - time.time() % 30 + 0.1)
    return TOTP(secret).now()


def _enrol(headers: dict[str, str]) -> str:
    setup = client.post(SETUP, json={"password": DEFAULT_PASSWORD}, headers=headers)
    assert setup.status_code == 200, setup.text
    secret: str = setup.json()["secret"]
    verify = client.post(VERIFY, json={"code": _fresh_code(secret)}, headers=headers)
    assert verify.status_code == 204, verify.text
    return secret


def _login_with(email: str, code: str) -> int:
    response = client.post(
        LOGIN, json={"identifier": email, "password": DEFAULT_PASSWORD, "totp_code": code}
    )
    status: int = response.status_code
    return status


def _mfa_enabled(headers: dict[str, str]) -> bool:
    enabled: bool = client.get("/api/v1/auth/me", headers=headers).json()["mfa_enabled"]
    return enabled


def test_setup_needs_the_password() -> None:
    _, headers = _account("mfa-password@example.com")

    assert client.post(SETUP, headers=headers).status_code == 422
    wrong = client.post(SETUP, json={"password": "not-the-password"}, headers=headers)
    assert wrong.status_code == 400
    assert wrong.json()["detail"] == "password is incorrect"


def test_a_session_alone_cannot_replace_the_authenticator() -> None:
    email = "mfa-takeover@example.com"
    _, headers = _account(email)
    secret = _enrol(headers)

    refused = client.post(SETUP, json={"password": "guess"}, headers=headers)
    assert refused.status_code == 400
    # MFA is still on, and the owner's authenticator still signs in.
    assert _mfa_enabled(headers)
    assert _login_with(email, _fresh_code(secret)) == 200


def test_an_unfinished_reset_keeps_the_current_authenticator() -> None:
    email = "mfa-reset@example.com"
    _, headers = _account(email)
    old_secret = _enrol(headers)

    setup = client.post(SETUP, json={"password": DEFAULT_PASSWORD}, headers=headers)
    assert setup.status_code == 200
    new_secret = setup.json()["secret"]
    assert new_secret != old_secret

    # Until the new one is confirmed, MFA stays on with the old one.
    assert _mfa_enabled(headers)
    assert _login_with(email, _fresh_code(old_secret)) == 200

    # Once confirmed, the new authenticator replaces the old.
    confirm = client.post(VERIFY, json={"code": _fresh_code(new_secret)}, headers=headers)
    assert confirm.status_code == 204
    assert _mfa_enabled(headers)
    old_code, new_code = TOTP(old_secret).now(), TOTP(new_secret).now()
    if old_code != new_code:
        assert _login_with(email, old_code) == 401


def test_a_login_code_works_once() -> None:
    email = "mfa-replay@example.com"
    _, headers = _account(email)
    secret = _enrol(headers)

    code = _fresh_code(secret)
    assert _login_with(email, code) == 200
    second = client.post(
        LOGIN, json={"identifier": email, "password": DEFAULT_PASSWORD, "totp_code": code}
    )
    assert second.status_code == 401
    assert second.json()["detail"] == "invalid TOTP code"


def test_verify_is_rate_limited() -> None:
    _, headers = _account("mfa-verify-limit@example.com")
    client.post(SETUP, json={"password": DEFAULT_PASSWORD}, headers=headers)

    statuses = [
        client.post(VERIFY, json={"code": "000000"}, headers=headers).status_code for _ in range(11)
    ]
    assert statuses[:10] == [400] * 10
    assert statuses[10] == 429


def test_a_setup_started_before_the_upgrade_can_still_be_confirmed() -> None:
    # Before pending secrets existed, setup wrote totp_secret and switched
    # MFA off; such a setup can still be finished.
    email = "mfa-legacy@example.com"
    account_id, headers = _account(email)
    secret = "JBSWY3DPEHPK3PXP"
    session = get_session_factory()()
    try:
        account = session.scalar(select(Account).where(Account.id == account_id))
        assert account is not None
        account.totp_secret = secret
        account.totp_enabled = False
        session.commit()
    finally:
        session.close()

    verify = client.post(VERIFY, json={"code": _fresh_code(secret)}, headers=headers)
    assert verify.status_code == 204
    assert _mfa_enabled(headers)
