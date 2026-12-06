"""The organisation's tax code catalogue: list, create, deactivate, and the
rate a code carries for a country and date. No rate is stored or entered
here; see app.domain.accounting.tax_codes for where each one is read from.
Bills and invoices resolve selected tax codes when a document is entered."""

import uuid
from datetime import UTC, date, datetime
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.compliance.resolver import wht_categories
from app.domain.accounting.tax_codes import (
    DEFAULT_PURCHASE_ROLE,
    DEFAULT_SALES_ROLE,
    VAT_TREATMENTS,
    ResolvedRate,
    TaxKind,
    resolve_rate,
    validate_definition,
)
from app.models.chart_account import ChartAccount
from app.models.tax_code import TaxCode
from app.schemas.posting_account_mappings import PostingAccountMappingOut
from app.schemas.tax_codes import (
    TaxCodeAccountOut,
    TaxCodeCreate,
    TaxCodeOptionsOut,
    TaxCodeOut,
    TaxCodeRateComponentOut,
    TaxCodeRateOut,
    TaxKindValue,
    VatTreatmentValue,
)
from app.services.jurisdiction import organisation_country
from app.services.posting import today_lagos
from app.services.posting_account_mappings import DEFAULT_ROLE_CODES, list_mappings


class TaxCodeNotFound(LookupError):
    pass


class TaxCodeConflict(ValueError):
    """A duplicate code or name, or a code that's already inactive."""


def _rate_out(rate: ResolvedRate, *, country_code: str, on: date) -> TaxCodeRateOut:
    return TaxCodeRateOut(
        country_code=country_code,
        on=on,
        status=rate.status.value,
        rate_ppm=rate.rate_ppm,
        components=[
            TaxCodeRateComponentOut(
                code=c.code,
                name=c.name,
                rate_ppm=c.rate_ppm,
                compound_on_previous=c.compound_on_previous,
            )
            for c in rate.components
        ],
        source=rate.source.value if rate.source else None,
        rule_set_id=rate.rule_set_id,
        reference=rate.reference,
    )


def _resolve(code: TaxCode, *, country_code: str, on: date) -> TaxCodeRateOut:
    rate = resolve_rate(
        TaxKind(code.kind),
        treatment=code.treatment,
        rule_category=code.rule_category,
        country_code=country_code,
        on=on,
    )
    return _rate_out(rate, country_code=country_code, on=on)


class _Accounts:
    """Each posting role's GL account, as postings would resolve it: the
    mapped account, else the role's default account if the chart has it."""

    def __init__(self, db: Session, org_id: uuid.UUID) -> None:
        self._db = db
        self._org_id = org_id
        self._mapped: dict[str, PostingAccountMappingOut] = {
            mapping.role: mapping for mapping in list_mappings(db, org_id=org_id)
        }

    def account(self, role: str) -> TaxCodeAccountOut:
        mapping = self._mapped.get(role)
        if mapping is not None:
            return TaxCodeAccountOut(
                role=role,
                mapped=True,
                chart_account_id=mapping.chart_account_id,
                account_code=mapping.account_code,
                account_number=mapping.account_number,
                account_name=mapping.account_name,
            )
        default_code = DEFAULT_ROLE_CODES.get(role)
        account = (
            self._db.scalar(
                select(ChartAccount).where(
                    ChartAccount.org_id == self._org_id,
                    ChartAccount.code == default_code,
                    ChartAccount.is_active.is_(True),
                )
            )
            if default_code is not None
            else None
        )
        return TaxCodeAccountOut(
            role=role,
            mapped=False,
            chart_account_id=account.id if account else None,
            account_code=account.code if account else None,
            account_number=account.account_number if account else None,
            account_name=account.name if account else None,
        )


def _to_out(code: TaxCode, accounts: _Accounts, *, country_code: str, on: date) -> TaxCodeOut:
    return TaxCodeOut(
        id=code.id,
        org_id=code.org_id,
        code=code.code,
        name=code.name,
        kind=cast(TaxKindValue, code.kind),
        treatment=cast(VatTreatmentValue | None, code.treatment),
        rule_category=code.rule_category,
        description=code.description,
        purchase_account=accounts.account(code.purchase_role),
        sales_account=accounts.account(code.sales_role),
        is_active=code.is_active,
        created_by=code.created_by,
        created_at=code.created_at,
        updated_at=code.updated_at,
        deactivated_at=code.deactivated_at,
        current_rate=_resolve(code, country_code=country_code, on=on),
    )


def list_tax_codes(
    db: Session, *, org_id: uuid.UUID, active: bool | None = None
) -> list[TaxCodeOut]:
    stmt = select(TaxCode).where(TaxCode.org_id == org_id)
    if active is not None:
        stmt = stmt.where(TaxCode.is_active.is_(active))
    codes = db.scalars(stmt.order_by(TaxCode.is_active.desc(), TaxCode.code)).all()
    if not codes:
        return []
    country = organisation_country(db, org_id)
    on = today_lagos()
    accounts = _Accounts(db, org_id)
    return [_to_out(code, accounts, country_code=country, on=on) for code in codes]


def _get(db: Session, *, org_id: uuid.UUID, tax_code_id: uuid.UUID) -> TaxCode:
    code = db.scalar(select(TaxCode).where(TaxCode.id == tax_code_id, TaxCode.org_id == org_id))
    if code is None:
        raise TaxCodeNotFound("tax code not found")
    return code


def create_tax_code(
    db: Session, *, org_id: uuid.UUID, actor_account_id: uuid.UUID, body: TaxCodeCreate
) -> TaxCodeOut:
    kind = TaxKind(body.kind)
    rule_category = body.rule_category.strip().lower() if body.rule_category else None
    purchase_role = body.purchase_role or DEFAULT_PURCHASE_ROLE[kind]
    sales_role = body.sales_role or DEFAULT_SALES_ROLE[kind]
    validate_definition(
        kind,
        treatment=body.treatment,
        rule_category=rule_category,
        purchase_role=purchase_role,
        sales_role=sales_role,
    )
    name = body.name.strip()
    if not name:
        raise ValueError("name the tax code")
    if db.scalar(select(TaxCode.id).where(TaxCode.org_id == org_id, TaxCode.code == body.code)):
        raise TaxCodeConflict(f"tax code {body.code} already exists")
    if db.scalar(
        select(TaxCode.id).where(TaxCode.org_id == org_id, func.lower(TaxCode.name) == name.lower())
    ):
        raise TaxCodeConflict(f"a tax code named {name!r} already exists")
    code = TaxCode(
        org_id=org_id,
        code=body.code,
        name=name,
        kind=kind.value,
        treatment=body.treatment,
        rule_category=rule_category,
        purchase_role=purchase_role,
        sales_role=sales_role,
        description=(body.description or "").strip() or None,
        created_by=actor_account_id,
    )
    db.add(code)
    db.flush()
    db.refresh(code)
    return _to_out(
        code,
        _Accounts(db, org_id),
        country_code=organisation_country(db, org_id),
        on=today_lagos(),
    )


def deactivate_tax_code(
    db: Session, *, org_id: uuid.UUID, tax_code_id: uuid.UUID, actor_account_id: uuid.UUID
) -> TaxCodeOut:
    code = _get(db, org_id=org_id, tax_code_id=tax_code_id)
    if not code.is_active:
        raise TaxCodeConflict(f"tax code {code.code} is already inactive")
    code.is_active = False
    code.deactivated_at = datetime.now(UTC)
    code.deactivated_by = actor_account_id
    db.flush()
    db.refresh(code)
    return _to_out(
        code,
        _Accounts(db, org_id),
        country_code=organisation_country(db, org_id),
        on=today_lagos(),
    )


def tax_code_rate(
    db: Session,
    *,
    org_id: uuid.UUID,
    tax_code_id: uuid.UUID,
    on: date | None = None,
    country_code: str | None = None,
) -> TaxCodeRateOut:
    """The code's rate in the country (the organisation's unless given) on
    the date (today in Lagos unless given). Raises ValueError for a country
    that isn't catalogued."""
    code = _get(db, org_id=org_id, tax_code_id=tax_code_id)
    country = (country_code or organisation_country(db, org_id)).strip().upper()
    return _resolve(code, country_code=country, on=on or today_lagos())


def tax_code_options(db: Session, *, org_id: uuid.UUID) -> TaxCodeOptionsOut:
    return TaxCodeOptionsOut(
        country_code=organisation_country(db, org_id),
        vat_treatments=[item.value for item in VAT_TREATMENTS],
        wht_categories=list(wht_categories()),
    )
