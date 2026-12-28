"""Hold a new TOTP secret apart until it is confirmed, and remember the last
code each account used.

Revision ID: 20261228totpreplay
Revises: 20261216direxpapproval
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "20261228totpreplay"
down_revision: Union[str, Sequence[str], None] = "20261216direxpapproval"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # A secret from /auth/totp/setup waits here until /auth/totp/verify
    # confirms it, so starting a setup never turns off MFA already on.
    op.add_column("accounts", sa.Column("totp_pending_secret", sa.String(length=64), nullable=True))
    # The 30-second step of the last code accepted at login: a code from that
    # step or an earlier one is refused, so each code works once.
    op.add_column("accounts", sa.Column("totp_last_used_step", sa.BigInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("accounts", "totp_last_used_step")
    op.drop_column("accounts", "totp_pending_secret")
