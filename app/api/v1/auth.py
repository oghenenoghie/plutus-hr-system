import uuid

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.compliance.multicountry import get_country_profile
from app.core.deps import get_current_claims, get_tenant_db, get_untenanted_db
from app.core.rate_limit import limiter
from app.core.security import (
    TokenClaims,
    create_access_token,
    create_refresh_token,
    decode_token,
    generate_totp_secret,
    totp_provisioning_uri,
    totp_time_step,
    verify_password,
    verify_totp,
)
from app.models import Account, Employee, Membership, Organisation, Role
from app.models.employee_login_code import EmployeeLoginCode
from app.schemas.auth import (
    LoginRequest,
    MeResponse,
    RefreshRequest,
    TokenResponse,
    TotpSetupRequest,
    TotpSetupResponse,
    TotpVerifyRequest,
)
from app.services.jurisdiction import payroll_available

router = APIRouter(prefix="/auth", tags=["auth"])


def _authentication_error(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


def _resolve_account(db: Session, identifier: str) -> Account | None:
    """A work email always contains '@'; a login_code (core/security.py's
    _LOGIN_CODE_ALPHABET) never does, so that's enough to tell them apart.
    employee_login_codes carries no RLS (see its model docstring), so this
    lookup works under the untenanted session /auth/login runs in, before
    any org — and therefore any tenant_session — is known.
    """
    if "@" in identifier:
        return db.scalar(select(Account).where(Account.email == identifier))
    login_code_row = db.scalar(
        select(EmployeeLoginCode).where(EmployeeLoginCode.login_code == identifier)
    )
    if login_code_row is None:
        return None
    return db.get(Account, login_code_row.account_id)


def _claim_totp_step(db: Session, account_id: uuid.UUID, step: int) -> bool:
    """Record `step` as the account's last used code, unless that code or a
    later one has already been used. One conditional UPDATE, so two logins
    racing with the same code can't both succeed."""
    claimed = db.scalar(
        update(Account)
        .where(
            Account.id == account_id,
            or_(Account.totp_last_used_step.is_(None), Account.totp_last_used_step < step),
        )
        .values(totp_last_used_step=step)
        .returning(Account.id)
    )
    return claimed is not None


@router.post("/login", response_model=TokenResponse)
@limiter.limit("10/minute")
def login(
    request: Request, body: LoginRequest, db: Session = Depends(get_untenanted_db)
) -> TokenResponse:
    account = _resolve_account(db, body.identifier)
    if (
        account is None
        or not account.is_active
        or not verify_password(body.password, account.password_hash)
    ):
        raise _authentication_error("invalid email/employee ID or password")

    memberships = list(db.scalars(select(Membership).where(Membership.account_id == account.id)))
    if not memberships:
        raise _authentication_error("account has no organisation membership")

    if body.org_id is not None:
        membership = next((m for m in memberships if m.org_id == body.org_id), None)
        if membership is None:
            raise _authentication_error("account is not a member of that organisation")
    elif len(memberships) == 1:
        membership = memberships[0]
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="account belongs to multiple organisations; specify org_id",
        )

    role = Role(membership.role)
    # MFA is opt-in for every role (via /auth/totp/setup + /auth/totp/verify
    # from the account's own security settings) rather than mandated by
    # role — enforced here only for accounts that have actually turned it
    # on, never as a login precondition.
    if account.totp_enabled:
        if not body.totp_code:
            # Structured (not a plain string like every other login error)
            # so the frontend can tell "credentials were fine, now ask for
            # the authenticator code" apart from a real failure — it drives
            # the login form's email/password-first, MFA-second UI.
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={
                    "code": "totp_required",
                    "message": "enter your authenticator code to continue",
                },
            )
        step = totp_time_step(account.totp_secret or "", body.totp_code)
        if step is None or not _claim_totp_step(db, account.id, step):
            raise _authentication_error("invalid TOTP code")

    return TokenResponse(
        access_token=create_access_token(account.id, membership.org_id, role.value),
        refresh_token=create_refresh_token(account.id, membership.org_id, role.value),
    )


@router.post("/refresh", response_model=TokenResponse)
@limiter.limit("20/minute")
def refresh(
    request: Request, body: RefreshRequest, db: Session = Depends(get_untenanted_db)
) -> TokenResponse:
    try:
        claims = decode_token(body.refresh_token, expected_type="refresh")
    except jwt.InvalidTokenError as exc:
        raise _authentication_error("invalid or expired refresh token") from exc

    # Re-derive role from the database rather than trusting the refresh
    # token's embedded claim: an admin changing this account's role (or
    # deactivating it) must take effect within one access-token lifetime,
    # not linger for the refresh token's whole 7-day window — silent
    # token refresh would otherwise keep minting tokens for a role the
    # account no longer holds.
    account = db.get(Account, claims.account_id)
    membership = db.scalar(
        select(Membership).where(
            Membership.account_id == claims.account_id, Membership.org_id == claims.org_id
        )
    )
    if account is None or not account.is_active or membership is None:
        raise _authentication_error("account or membership no longer valid")

    role = membership.role.value
    return TokenResponse(
        access_token=create_access_token(claims.account_id, claims.org_id, role),
        refresh_token=create_refresh_token(claims.account_id, claims.org_id, role),
    )


@router.post("/totp/setup", response_model=TotpSetupResponse)
@limiter.limit("10/minute")
def totp_setup(
    request: Request,
    body: TotpSetupRequest,
    claims: TokenClaims = Depends(get_current_claims),
    db: Session = Depends(get_untenanted_db),
) -> TotpSetupResponse:
    account = db.get(Account, claims.account_id)
    if account is None:
        raise _authentication_error("account not found")
    # A session alone, which is all a stolen token gives, can't enrol an
    # authenticator: the account's password is asked again.
    if not verify_password(body.password, account.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="password is incorrect")

    # The new secret waits until /auth/totp/verify confirms it. MFA already
    # on keeps using the current one meanwhile, so starting a reset neither
    # turns MFA off nor locks the owner out if it is abandoned.
    secret = generate_totp_secret()
    account.totp_pending_secret = secret
    db.add(account)
    db.flush()

    return TotpSetupResponse(
        secret=secret, provisioning_uri=totp_provisioning_uri(secret, account.email)
    )


@router.post("/totp/verify", status_code=status.HTTP_204_NO_CONTENT)
@limiter.limit("10/minute")
def totp_verify(
    request: Request,
    body: TotpVerifyRequest,
    claims: TokenClaims = Depends(get_current_claims),
    db: Session = Depends(get_untenanted_db),
) -> None:
    account = db.get(Account, claims.account_id)
    if account is None:
        raise _authentication_error("no pending TOTP setup for this account")
    pending = account.totp_pending_secret
    if pending is None and account.totp_secret and not account.totp_enabled:
        # A setup started before secrets were held apart.
        pending = account.totp_secret
    if pending is None:
        raise _authentication_error("no pending TOTP setup for this account")
    if not verify_totp(pending, body.code):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid TOTP code")

    account.totp_secret = pending
    account.totp_pending_secret = None
    account.totp_enabled = True
    # A new secret's codes have nothing to do with the old one's.
    account.totp_last_used_step = None
    db.add(account)


@router.get("/me", response_model=MeResponse)
def me(
    claims: TokenClaims = Depends(get_current_claims), db: Session = Depends(get_tenant_db)
) -> MeResponse:
    org = db.get(Organisation, claims.org_id)
    if org is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="organisation not visible"
        )
    account = db.get(Account, claims.account_id)
    country = get_country_profile(org.country_code)
    display_name = db.scalar(
        select(Employee.full_name)
        .where(Employee.org_id == claims.org_id, Employee.account_id == claims.account_id)
        .limit(1)
    )
    return MeResponse(
        account_id=claims.account_id,
        org_id=claims.org_id,
        role=claims.role,
        org_name=org.name,
        mfa_enabled=account.totp_enabled if account is not None else False,
        country_code=country.code,
        country_name=country.name,
        currency=country.currency,
        payroll_available=payroll_available(country),
        email=account.email if account is not None else None,
        display_name=display_name,
    )
