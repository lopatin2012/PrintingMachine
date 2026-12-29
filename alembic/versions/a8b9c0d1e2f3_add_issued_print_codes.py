"""add issued_print_codes table for persistent DataMatrix code issuance

Revision ID: a8b9c0d1e2f3
Revises: f1a2b3c4d5e6
Create Date: 2026-12-29 12:00:00.000000
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a8b9c0d1e2f3'
down_revision: Union[str, Sequence[str], None] = 'f1a2b3c4d5e6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'issued_print_codes',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('token', sa.String(length=128), nullable=False, comment='Токен выдачи для формы печати'),
        sa.Column('user_id', sa.UUID(), nullable=False, comment='id пользователя'),
        sa.Column('product_id', sa.UUID(), nullable=False, comment='id продукта'),
        sa.Column('template_id', sa.UUID(), nullable=False, comment='id шаблона'),
        sa.Column('first_box', sa.Integer(), nullable=False, comment='Номер первой коробки выдачи'),
        sa.Column('amount', sa.Integer(), nullable=False, comment='Количество выданных кодов'),
        sa.Column('codes', sa.Text(), nullable=False, comment='JSON-список выданных кодов DataMatrix'),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
            comment='Дата выдачи',
        ),
        sa.ForeignKeyConstraint(['product_id'], ['products.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['template_id'], ['code_templates.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('token'),
        comment='Выданные коды DataMatrix (.txt → печать)',
    )
    op.create_index('ix_issued_print_codes_created_at', 'issued_print_codes', ['created_at'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_issued_print_codes_created_at', table_name='issued_print_codes')
    op.drop_table('issued_print_codes')
