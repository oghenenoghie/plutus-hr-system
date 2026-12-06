import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class TaxCode(Base):
    """A tax code in the organisation's catalogue (audit §21.2, Phase 10).

    There is deliberately no rate column: a code points at where its rate is
    kept (a VAT treatment, or a withholding-tax category of the compliance
    rules), and the rate is resolved for a country and date when it's needed
    (app.domain.accounting.tax_codes). Its GL accounts are the accounts the
    organisation maps its posting roles to.
    """

    __tablename__ = "tax_codes"
    __table_args__ = (
        UniqueConstraint("org_id", "code", name="uq_tax_codes_org_code"),
        UniqueConstraint("org_id", "name", name="uq_tax_codes_org_name"),
        CheckConstraint("kind IN ('vat', 'wht')", name="ck_tax_codes_kind"),
        CheckConstraint(
            "(kind = 'vat' AND treatment IN ('standard', 'zero_rated', 'exempt', 'out_of_scope')"
            " AND rule_category IS NULL)"
            " OR (kind = 'wht' AND treatment IS NULL AND rule_category IS NOT NULL)",
            name="ck_tax_codes_rate_reference",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("organisations.id", ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # VAT: how the supply is treated (standard, zero_rated, exempt, out_of_scope).
    treatment: Mapped[str | None] = mapped_column(String(16))
    # WHT: the category in the compliance rule version (e.g. goods, services).
    rule_category: Mapped[str | None] = mapped_column(String(64))
    purchase_role: Mapped[str] = mapped_column(String(64), nullable=False)
    sales_role: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500))
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deactivated_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True))
