import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class ExpenseStatus(str, enum.Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    REIMBURSED = "reimbursed"


class ExpensePaymentMethod(str, enum.Enum):
    # Paid out through the next pay run's disbursement, alongside net pay.
    REIMBURSEMENT = "reimbursement"
    # Paid directly (e.g. a one-off bank transfer), outside payroll —
    # chosen per claim, since not every reimbursable expense should wait
    # for the next pay cycle.
    DIRECT_PAYMENT = "direct_payment"


class Expense(Base):
    """An employee's out-of-pocket claim for reimbursement.

    accounting_category_id links the claim to one of the organisation's
    expenditure categories (accounting_categories, the catalogue bills and
    invoices use), and on approval the claim is charged to that category's
    mapped expense account. category keeps the name as text: the name the
    claim was filed under, kept for history. Claims filed before categories
    existed, or in an organisation that has none, have no category link and
    are charged to the default employee expense account. Mutable status,
    same as leave_requests/loans — not append-only.
    """

    __tablename__ = "expenses"
    __table_args__ = (
        Index("ix_expenses_org_accounting_category", "org_id", "accounting_category_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("organisations.id", ondelete="CASCADE"), nullable=False
    )
    employee_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("employees.id", ondelete="CASCADE"), nullable=False
    )

    # Wide enough for any accounting category name (String(120)).
    category: Mapped[str] = mapped_column(String(120), nullable=False)
    accounting_category_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("accounting_categories.id", ondelete="RESTRICT")
    )
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expense_date: Mapped[date] = mapped_column(Date, nullable=False)
    # A link to an uploaded receipt image/PDF, same "URL reference, no file
    # storage of our own" pattern as EmployeeDocument/TrainingCourseAttachment
    # (Employee.photo_version is the one exception — see its own docstring) —
    # optional since a missing receipt is a policy question for the
    # approver, never a submission blocker.
    receipt_url: Mapped[str | None] = mapped_column(String(2048))
    payment_method: Mapped[ExpensePaymentMethod] = mapped_column(
        Enum(
            ExpensePaymentMethod,
            name="expense_payment_method",
            values_callable=lambda m: [x.value for x in m],
        ),
        nullable=False,
        default=ExpensePaymentMethod.REIMBURSEMENT,
    )
    status: Mapped[ExpenseStatus] = mapped_column(
        Enum(ExpenseStatus, name="expense_status", values_callable=lambda m: [x.value for x in m]),
        nullable=False,
        default=ExpenseStatus.PENDING,
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reimbursed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExpensePolicyLimit(Base):
    """An org's optional per-category spending cap. No row for a category
    means no cap, not zero.

    A limit linked to an expenditure category (accounting_category_id) caps
    every claim filed under that category; a category has at most one. A
    limit with no link is keyed on its text alone, as limits were before
    categories existed, and caps claims filed with exactly that text. The
    text of a linked limit is the category's name when the link was made,
    kept for history (a category can be renamed later)."""

    __tablename__ = "expense_policy_limits"
    __table_args__ = (
        UniqueConstraint("org_id", "category", name="uq_expense_policy_limit"),
        Index(
            "uq_expense_policy_limit_accounting_category",
            "org_id",
            "accounting_category_id",
            unique=True,
            postgresql_where=text("accounting_category_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("organisations.id", ondelete="CASCADE"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(120), nullable=False)
    accounting_category_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("accounting_categories.id", ondelete="RESTRICT")
    )
    max_amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
