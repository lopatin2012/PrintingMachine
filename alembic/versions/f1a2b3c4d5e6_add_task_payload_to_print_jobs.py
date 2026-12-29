"""add task_payload to print_jobs for queue recovery after restart

Revision ID: f1a2b3c4d5e6
Revises: e5f6a7b8c9d0
Create Date: 2026-12-29 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'f1a2b3c4d5e6'
down_revision: Union[str, Sequence[str], None] = 'e5f6a7b8c9d0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # Параметры PrintTask (ZPL, коды DataMatrix, раскладка и т.п.) в сжатом
    # виде — чтобы после перезапуска сервиса восстановить прерванные задания.
    op.add_column(
        'print_jobs',
        sa.Column(
            'task_payload',
            sa.LargeBinary(),
            nullable=True,
            comment='Сжатый JSON с параметрами PrintTask для восстановления после рестарта',
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('print_jobs', 'task_payload')
