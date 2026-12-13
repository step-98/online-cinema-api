"""add refund pending payment status

Revision ID: 635134868066
Revises: d5ae2a7bf454
Create Date: 2026-12-11 20:50:20.121349

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '635134868066'
down_revision: Union[str, Sequence[str], None] = 'd5ae2a7bf454'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Alembic does not notice new values of an enum, so this is written by hand.
    # PostgreSQL 12+ allows it inside a transaction, as long as the new value is not used in the same one.
    op.execute("ALTER TYPE paymentstatusenum ADD VALUE IF NOT EXISTS 'REFUND_PENDING'")


def downgrade() -> None:
    """Downgrade schema."""
    # PostgreSQL cannot remove a value from an enum, so the type is replaced by one without it.
    # A refund that was still pending counts as successful again: nobody has confirmed the money as returned.
    op.execute("UPDATE payments SET status = 'SUCCESSFUL' WHERE status = 'REFUND_PENDING'")
    op.execute("ALTER TYPE paymentstatusenum RENAME TO paymentstatusenum_old")
    op.execute("CREATE TYPE paymentstatusenum AS ENUM ('SUCCESSFUL', 'CANCELED', 'REFUNDED')")
    op.execute(
        "ALTER TABLE payments ALTER COLUMN status TYPE paymentstatusenum USING status::text::paymentstatusenum"
    )
    op.execute("DROP TYPE paymentstatusenum_old")
