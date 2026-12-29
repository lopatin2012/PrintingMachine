"""file printing — nullable product/template and source_file in print_jobs

Revision ID: e5f6a7b8c9d0
Revises: d3e4f5a6b7c8
Create Date: 2026-12-13 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'e5f6a7b8c9d0'
down_revision: Union[str, Sequence[str], None] = 'd3e4f5a6b7c8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Печать DataMatrix из файла не привязана к продукту и шаблону: коды берутся
    # из загруженного файла. Поэтому внешние ключи становятся необязательными,
    # а имя файла сохраняем для истории заданий.
    op.alter_column(
        'print_jobs',
        'product_id',
        existing_type=sa.UUID(),
        nullable=True,
        existing_comment='id продукта',
        comment='id продукта (NULL — печать DataMatrix из файла)',
    )
    op.alter_column(
        'print_jobs',
        'template_id',
        existing_type=sa.UUID(),
        nullable=True,
        existing_comment='id шаблона',
        comment='id шаблона (NULL — печать DataMatrix из файла)',
    )
    op.add_column(
        'print_jobs',
        sa.Column(
            'source_file', sa.String(length=255), nullable=True, comment='Имя файла при печати DataMatrix из файла'
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('print_jobs', 'source_file')
    op.alter_column(
        'print_jobs',
        'template_id',
        existing_type=sa.UUID(),
        nullable=False,
        existing_comment='id шаблона (NULL — печать DataMatrix из файла)',
        comment='id шаблона',
    )
    op.alter_column(
        'print_jobs',
        'product_id',
        existing_type=sa.UUID(),
        nullable=False,
        existing_comment='id продукта (NULL — печать DataMatrix из файла)',
        comment='id продукта',
    )
