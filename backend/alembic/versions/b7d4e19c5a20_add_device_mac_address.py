"""add mac_address to devices

Revision ID: b7d4e19c5a20
Revises: a3f2b7c91e04
Create Date: 2026-12-29 20:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'b7d4e19c5a20'
down_revision: Union[str, Sequence[str], None] = 'a3f2b7c91e04'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('devices', sa.Column('mac_address', sa.String(length=17), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('devices', 'mac_address')
