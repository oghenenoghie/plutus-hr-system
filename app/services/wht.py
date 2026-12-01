import uuid
from datetime import date

from sqlalchemy.orm import Session

from app.compliance.models import RuleVersion
from app.domain.accounting.posting_rules import PostingLine
from app.domain.payroll.deadlines import wht_deadline
from app.domain.payroll.wht import compute_wht
from app.models.contractor import Contractor
from app.models.journal_entry import JournalSourceType
from app.models.statutory_liability import LiabilityScheme, StatutoryLiability
from app.models.wht_payment import WhtPayment
from app.services.accounting_periods import require_open_period
from app.services.chart_accounts import seed_default_chart_of_accounts
from app.services.posting import post_journal, today_lagos
from app.services.posting_account_mappings import resolve_default_posting_code


class MissingContractorTinError(Exception):
    """A contractor payment must not proceed without a valid TIN — the
    same pre-payment gate employees get before a payroll run
    (nigeria-statutory-compliance.md §8: 'validate vendor TIN too')."""


def record_contractor_payment(
    db: Session,
    *,
    org_id: uuid.UUID,
    contractor: Contractor,
    category: str,
    gross_amount_minor: int,
    payment_date: date,
    rules: RuleVersion,
    cash_account_code: str | None = None,
    actor_account_id: uuid.UUID | None = None,
) -> WhtPayment:
    """Withhold tax at source on one contractor/vendor payment, resolved by
    service category (§8 — never a flat rate), post the balanced ledger
    entries, and raise the corresponding statutory liability the same way
    a pay run would for PAYE/pension/NHF/NSITF.

    Postings: Dr contractor_expense (gross) / Cr cash (net) + Cr
    wht_payable (withheld) — the employer's full cost is the gross amount,
    of which only the net actually leaves the bank; the withheld portion
    becomes a liability owed to the NRS, not company cash.
    """
    if not contractor.tin or not contractor.tin.strip():
        raise MissingContractorTinError("contractor has no valid TIN; payment must not proceed")
    if gross_amount_minor <= 0:
        raise ValueError("gross_amount_minor must be positive")
    # D13: this writes ledger lines directly (dated today by created_at), so
    # it checks the lock date itself, for the payment date and for today.
    require_open_period(db, org_id=org_id, entry_date=payment_date)
    require_open_period(db, org_id=org_id, entry_date=today_lagos())

    wht_amount_minor = compute_wht(gross_amount_minor, category, rules.wht)
    net_amount_minor = gross_amount_minor - wht_amount_minor
    due_date = wht_deadline(payment_date, rules.wht)

    # Generated client-side (not a DB default) so the certificate number
    # can be derived from it at construction time — wht_payments is
    # append-only, so there is no later UPDATE to set it after the fact.
    payment_id = uuid.uuid4()
    payment = WhtPayment(
        id=payment_id,
        org_id=org_id,
        contractor_id=contractor.id,
        category=category,
        gross_amount_minor=gross_amount_minor,
        wht_amount_minor=wht_amount_minor,
        net_amount_minor=net_amount_minor,
        payment_date=payment_date,
        due_date=due_date,
        certificate_number=f"WHT-{payment_id}",
        rule_version_id=rules.id,
    )
    db.add(payment)

    # Omit the WHT payable line when rounding produces zero; ledger lines
    # are single-sided and nonzero by design.
    seed_default_chart_of_accounts(db, org_id=org_id)
    expense_code = resolve_default_posting_code(
        db, org_id=org_id, default_code="contractor_expense"
    )
    cash_code = cash_account_code or resolve_default_posting_code(
        db, org_id=org_id, default_code="cash"
    )
    lines = [
        PostingLine(expense_code, debit_minor=gross_amount_minor),
        PostingLine(cash_code, credit_minor=net_amount_minor),
    ]
    if wht_amount_minor > 0:
        wht_code = resolve_default_posting_code(db, org_id=org_id, default_code="wht_payable")
        lines.append(PostingLine(wht_code, credit_minor=wht_amount_minor))

    post_journal(
        db,
        org_id=org_id,
        entry_date=payment_date,
        source_type=JournalSourceType.CONTRACTOR_PAYMENT,
        source_id=payment.id,
        source_event="contractor.payment",
        description=f"Contractor payment to {contractor.name}, {payment_date}",
        actor_account_id=actor_account_id,
        lines=lines,
    )
    if wht_amount_minor > 0:
        db.add(
            StatutoryLiability(
                org_id=org_id,
                pay_run_id=None,
                scheme=LiabilityScheme.WHT,
                authority=rules.wht.authority,
                base_minor=gross_amount_minor,
                amount_minor=wht_amount_minor,
                period_start=payment_date,
                period_end=payment_date,
                due_date=due_date,
            )
        )

    db.flush()
    return payment
