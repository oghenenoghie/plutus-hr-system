import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class PayrollStatementAllocation(Base):
    """An immutable allocation of an outgoing bank statement line to a payslip.

    Positive allocated_minor is the amount settled in the organisation currency.
    Multiple statement lines may settle one payslip in instalments; one statement
    line may settle multiple payslips. Corrections are recorded as new reversal
    records rather than mutating the original allocation.
    """

    __tablename__ = "payroll_statement_allocations"
    __table_args__ = (
        CheckConstraint("allocated_minor > 0", name="ck_payroll_stmt_alloc_positive"),
        UniqueConstraint("statement_line_id", "payslip_id", name="uq_payroll_stmt_alloc_line_payslip"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("organisations.id", ondelete="CASCADE"), nullable=False)
    statement_line_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("bank_statement_lines.id", ondelete="CASCADE"), nullable=False)
    payslip_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("payslips.id", ondelete="RESTRICT"), nullable=False)
    allocated_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
