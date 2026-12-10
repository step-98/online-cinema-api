"""restrict order item movie foreign key

Revision ID: d5ae2a7bf454
Revises: 9db14cd168ee
Create Date: 2026-12-09 23:47:11.705099

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd5ae2a7bf454'
down_revision: Union[str, Sequence[str], None] = '9db14cd168ee'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # An order item must keep its movie: deleting a movie that is part of an order is no longer allowed.
    op.drop_constraint("order_items_movie_id_fkey", "order_items", type_="foreignkey")
    op.create_foreign_key(
        "order_items_movie_id_fkey", "order_items", "movies", ["movie_id"], ["id"], ondelete="RESTRICT"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint("order_items_movie_id_fkey", "order_items", type_="foreignkey")
    op.create_foreign_key(
        "order_items_movie_id_fkey", "order_items", "movies", ["movie_id"], ["id"], ondelete="CASCADE"
    )
