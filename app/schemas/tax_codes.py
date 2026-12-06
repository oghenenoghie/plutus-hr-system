import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

TaxKindValue = Literal["vat", "wht"]
VatTreatmentValue = Literal["standard", "zero_rated", "exempt", "out_of_scope"]
RateStatusValue = Literal["sourced", "by_treatment", "unavailable"]
RateSourceValue = Literal["transaction_tax_engine", "standard_vat_rates", "compliance_rule_version"]


class TaxCodeCreate(BaseModel):
    # A rate can't be sent: it is never stored on a code (audit A12).
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=2, max_length=32, pattern=r"^[A-Z0-9][A-Z0-9_-]*$")
    name: str = Field(min_length=1, max_length=120)
    kind: TaxKindValue
    treatment: VatTreatmentValue | None = None  # VAT codes only
    rule_category: str | None = Field(default=None, max_length=64)  # WHT codes only
    # Default to the kind's posting roles (app.domain.accounting.tax_codes).
    purchase_role: str | None = Field(default=None, max_length=64)
    sales_role: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=500)


class TaxCodeAccountOut(BaseModel):
    """The GL account a posting role leads to, from the posting account
    mappings; the account fields are null when the role leads nowhere."""

    role: str
    mapped: bool  # set in the posting account mappings, not the default account
    chart_account_id: uuid.UUID | None
    account_code: str | None
    account_number: str | None
    account_name: str | None


class TaxCodeRateComponentOut(BaseModel):
    code: str
    name: str
    rate_ppm: int
    compound_on_previous: bool


class TaxCodeRateOut(BaseModel):
    country_code: str
    on: date
    status: RateStatusValue
    rate_ppm: int | None
    components: list[TaxCodeRateComponentOut]
    source: RateSourceValue | None
    rule_set_id: str | None
    reference: str


class TaxCodeOut(BaseModel):
    id: uuid.UUID
    org_id: uuid.UUID
    code: str
    name: str
    kind: TaxKindValue
    treatment: VatTreatmentValue | None
    rule_category: str | None
    description: str | None
    purchase_account: TaxCodeAccountOut
    sales_account: TaxCodeAccountOut
    is_active: bool
    created_by: uuid.UUID | None
    created_at: datetime
    updated_at: datetime
    deactivated_at: datetime | None
    # Resolved for the organisation's country on today's date.
    current_rate: TaxCodeRateOut


class TaxCodeOptionsOut(BaseModel):
    country_code: str
    vat_treatments: list[VatTreatmentValue]
    wht_categories: list[str]
