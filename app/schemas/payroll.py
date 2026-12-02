import uuid
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel

from app.domain.payroll.frequency import PayFrequency
from app.domain.payroll.run_type import PayRunType
from app.models.pay_run import PayRunStatus
from app.models.pay_run_variance_flag import VarianceFlagType
from app.models.payslip_delivery import PayslipDeliveryStatus
from app.models.payslip_disbursement_record import DisbursementStatus


class PayRunCreate(BaseModel):
    period_start: date
    period_end: date
    frequency: PayFrequency
    employee_ids: list[uuid.UUID] | None = None  # None = every active employee
    run_type: PayRunType = PayRunType.REGULAR
    # Per-employee one-off taxable amount for this run only (bonus,
    # 13th-month, arrears) — see PayRun.extra_earnings_minor. Any employee
    # not listed here gets 0. Ignored for employees outside employee_ids.
    extra_earnings_by_employee: dict[uuid.UUID, int] = {}


class PayRunValidateRequest(BaseModel):
    override_variance: bool = False


class PayRunReverseBody(BaseModel):
    # Required to reverse a run that has a statutory liability already
    # filed or remitted — see reverse_pay_run's own docstring for why this
    # can't be decided silently.
    acknowledge_filed_or_remitted: bool = False


class PayRunOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    period_start: date
    period_end: date
    frequency: PayFrequency
    status: PayRunStatus
    run_type: PayRunType
    employee_ids: list[uuid.UUID]
    rule_version_id: str | None
    employee_count: int
    gross_minor: int
    net_minor: int
    created_at: datetime
    validated_at: datetime | None
    locked_at: datetime | None
    locked_by: uuid.UUID | None
    disbursed_at: datetime | None
    disbursed_by: uuid.UUID | None
    reversed_at: datetime | None

    model_config = {"from_attributes": True}


class PayRunVarianceFlagOut(BaseModel):
    id: uuid.UUID
    pay_run_id: uuid.UUID
    employee_id: uuid.UUID
    flag_type: VarianceFlagType
    detail: dict[str, Any]
    acknowledged: bool
    acknowledged_at: datetime | None
    created_at: datetime

    model_config = {"from_attributes": True}


class PayslipStatutoryLineOut(BaseModel):
    code: str
    name: str
    kind: str  # employee_contribution, employer_contribution or income_tax
    authority: str
    base_minor: int
    rate_ppm: int | None
    amount_minor: int
    due_date: date
    rule_set_id: str
    source: str

    model_config = {"from_attributes": True}


class PayslipOut(BaseModel):
    id: uuid.UUID
    pay_run_id: uuid.UUID
    employee_id: uuid.UUID
    period_start: date
    period_end: date
    gross_minor: int
    pensionable_pay_minor: int
    pension_employee_minor: int
    pension_employer_minor: int
    nhf_minor: int
    paye_minor: int
    net_minor: int
    cumulative_chargeable_income_minor: int
    rule_version_id: str
    derivation: dict[str, Any]
    # An engine country's statutory lines; empty for a Nigerian payslip,
    # whose figures are the pension, NHF and PAYE fields above.
    statutory_lines: list[PayslipStatutoryLineOut] = []
    created_at: datetime

    model_config = {"from_attributes": True}


class PayslipDeliveryOut(BaseModel):
    id: uuid.UUID
    payslip_id: uuid.UUID
    status: PayslipDeliveryStatus
    recipient_email: str
    provider_message_id: str | None
    error: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class DisbursementOut(BaseModel):
    csv_content: str
    total_minor: int
    skipped_employee_numbers: list[str]


class DisbursementOutcomeCreate(BaseModel):
    status: DisbursementStatus
    reference: str | None = None
    note: str | None = None


class DisbursementOutcomeOut(BaseModel):
    id: uuid.UUID
    payslip_id: uuid.UUID
    status: DisbursementStatus
    reference: str | None
    note: str | None
    recorded_by: uuid.UUID | None
    created_at: datetime

    model_config = {"from_attributes": True}


class PayRunReadinessIssueOut(BaseModel):
    employee_id: uuid.UUID
    employee_number: str
    full_name: str
    # missing_tin (blocker), missing_email, missing_bank_account,
    # unverified_bank_account (warnings)
    code: str
    severity: str  # "blocker" stops validation; "warning" doesn't
    message: str

    model_config = {"from_attributes": True}


class StatutoryChargeOut(BaseModel):
    scheme: str  # paye, pension, nhf, nsitf, itf, or a country's line codes
    name: str
    state: str | None  # PAYE is collected by each state of residence
    employee_minor: int  # comes out of employees' pay
    employer_minor: int  # paid by the employer on top of gross
    total_minor: int
    base_minor: int | None
    authority: str | None
    due_date: date | None


class PayRunStatutoryChargesOut(BaseModel):
    basis: str  # "preview": worked out, nothing posted; "posted": the liabilities on record
    charges: list[StatutoryChargeOut]
    employee_deductions_minor: int
    employer_costs_minor: int
    note: str | None




class DisbursementStatusLineOut(BaseModel):
    payslip_id: uuid.UUID
    employee_id: uuid.UUID
    employee_number: str
    employee_name: str
    net_minor: int
    status: DisbursementStatus | None
    attempt_count: int
    latest_reference: str | None
    latest_note: str | None
    last_recorded_at: datetime | None


class PayRunDisbursementReconciliationOut(BaseModel):
    pay_run_id: uuid.UUID
    employee_count: int
    expected_total_minor: int
    settled_total_minor: int
    failed_total_minor: int
    pending_total_minor: int
    outstanding_total_minor: int
    settled_count: int
    failed_count: int
    pending_count: int
    reconciliation_status: str
    exceptions: list[DisbursementStatusLineOut]
