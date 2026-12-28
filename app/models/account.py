import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, String, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class Account(Base):
    """A human identity. Not tenant business data — no RLS. What an account
    can see per-organisation is governed by its Membership rows and, from
    there, the RLS-scoped tenant tables.
    """

    __tablename__ = "accounts"

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    totp_secret: Mapped[str | None] = mapped_column(String(64))
    totp_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # A secret from /auth/totp/setup, unused until /auth/totp/verify
    # confirms it: MFA already on keeps using totp_secret meanwhile.
    totp_pending_secret: Mapped[str | None] = mapped_column(String(64))
    # The time step of the last code accepted at login; a code from that step
    # or an earlier one is refused, so each code works once.
    totp_last_used_step: Mapped[int | None] = mapped_column(BigInteger)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
