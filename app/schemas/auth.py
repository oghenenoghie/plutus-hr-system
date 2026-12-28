import uuid

from pydantic import BaseModel


class LoginRequest(BaseModel):
    # Either a work email or an employee's login_code — see
    # auth.py::_resolve_account for how the two are told apart. Deliberately
    # not EmailStr: a login_code isn't email-shaped, and validating it as
    # one would reject every code-based login before it's even checked.
    identifier: str
    password: str
    org_id: uuid.UUID | None = None
    totp_code: str | None = None


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    refresh_token: str


class TotpSetupRequest(BaseModel):
    # The account's password, asked again: a session alone, which a stolen
    # token is, must not be enough to enrol an authenticator.
    password: str


class TotpSetupResponse(BaseModel):
    secret: str
    provisioning_uri: str


class TotpVerifyRequest(BaseModel):
    code: str


class MeResponse(BaseModel):
    account_id: uuid.UUID
    org_id: uuid.UUID
    role: str
    org_name: str
    mfa_enabled: bool
    # The organisation's country and the currency every amount is in, for
    # every role (only an admin can read GET /organisation), and whether
    # payroll and statutory tax can run there yet.
    country_code: str
    country_name: str
    currency: str
    payroll_available: bool
    # Who is signed in, for the app's greeting and account menu: the
    # account's email, and the name on the employee record linked to it
    # (None when the account has no employee record, e.g. an outside
    # accountant).
    email: str | None = None
    display_name: str | None = None
