import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.accounting.posting_rules import PostingLine
from app.models.chart_account import AccountType, ChartAccount
from app.models.company_bank_account import CompanyBankAccount
from app.models.journal_entry import JournalSourceType
from app.services.chart_accounts import (
    OPENING_BALANCE_EQUITY_ACCOUNT,
    seed_opening_balance_equity_account,
)
from app.services.posting import post_journal
from app.services.posting_account_mappings import resolve_posting_account_code
    OPENING_BALANCE_EQUITY_ACCOUNT,
    seed_opening_balance_equity_account,
)
from app.services.posting import post_journal
from app.services.posting_account_mappings import resolve_posting_account_code


def _asset_account_or_raise(db: Session, *, org_id: uuid.UUID, code: str) -> ChartAccount:
    account = db.scalar(
        select(ChartAccount).where(ChartAccount.org_id == org_id, ChartAccount.code == code)
    )
    if account is None or account.type != AccountType.ASSET:
        raise ValueError(f"{code!r} is not a known asset account")
    return account


def register_company_bank_account(
    db: Session,
    *,
    org_id: uuid.UUID,
    bank_name: str,
    account_number: str,
    account_name: str,
    chart_account_code: str,
) -> CompanyBankAccount:
    _asset_account_or_raise(db, org_id=org_id, code=chart_account_code)

    bank_account = CompanyBankAccount(
        org_id=org_id,
        bank_name=bank_name,
        account_number=account_number,
        account_name=account_name,
        chart_account_code=chart_account_code,
    )
    db.add(bank_account)
    db.flush()
    return bank_account


def list_company_bank_accounts(db: Session, *, org_id: uuid.UUID) -> list[CompanyBankAccount]:
    return list(
        db.scalars(
            select(CompanyBankAccount)
            .where(CompanyBankAccount.org_id == org_id)
            .order_by(CompanyBankAccount.created_at)
        )
    )


def post_bank_opening_balance(
    db: Session,
    bank_account: CompanyBankAccount,
    *,
    amount_minor: int,
    opening_date: date,
    actor_account_id: uuid.UUID | None = None,
) -> CompanyBankAccount:
    """Post the brought-forward balance for a bank account once.

    A positive balance debits the bank asset and credits opening equity;
    an overdraft reverses those sides. The journal source key prevents a
    second opening balance from being added to the same bank account.
    """
    if amount_minor == 0:
        raise ValueError("opening balance must not be zero")

    seed_opening_balance_equity_account(db, org_id=bank_account.org_id)
    equity_code = resolve_posting_account_code(
        db,
        org_id=bank_account.org_id,
        role="OPENING_BALANCE_EQUITY",
        fallback_code=OPENING_BALANCE_EQUITY_ACCOUNT,
    )
    if amount_minor > 0:
        lines = [
            PostingLine(bank_account.chart_account_code, debit_minor=amount_minor),
            PostingLine(equity_code, credit_minor=amount_minor),
        ]
    else:
        lines = [
            PostingLine(equity_code, debit_minor=-amount_minor),
            PostingLine(bank_account.chart_account_code, credit_minor=-amount_minor),
        ]

    post_journal(
        db,
        org_id=bank_account.org_id,
        entry_date=opening_date,
        source_type=JournalSourceType.OPENING_BALANCE,
        source_id=bank_account.id,
        source_event="company_bank_account.opening_balance",
        description=f"Opening balance — {bank_account.bank_name} {bank_account.account_number}",
        actor_account_id=actor_account_id,
        lines=lines,
    )
    db.flush()
    return bank_account
