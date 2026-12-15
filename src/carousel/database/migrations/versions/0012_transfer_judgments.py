"""Expert judgments of Method Transfers: append-only (plan task 36).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-15
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0012'
down_revision: Union[str, None] = '0011'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'transfer_judgments',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('annotator', sa.String(length=64), nullable=False),
        sa.Column('hypothesis_key', sa.String(length=32), nullable=False),
        sa.Column('radar_id', sa.Text(), nullable=False),
        sa.Column('run_id', sa.Text(), nullable=False),
        sa.Column('paper_id', sa.Text(), nullable=False),
        sa.Column('judgment', sa.String(length=16), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('ranking_version', sa.String(length=32), nullable=False),
        sa.Column('transfer_version', sa.String(length=32), nullable=False),
        sa.Column('shared_version', sa.Text(), nullable=False),
        sa.Column('at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("judgment IN ('useful', 'plausible', 'not_a_transfer')", name=op.f('ck_transfer_judgments_judgment')),
        sa.ForeignKeyConstraint(['paper_id'], ['papers.id'], name=op.f('fk_transfer_judgments_paper_id_papers')),
        sa.ForeignKeyConstraint(['radar_id'], ['radars.id'], name=op.f('fk_transfer_judgments_radar_id_radars'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['run_id'], ['recommendation_runs.id'],
                                name=op.f('fk_transfer_judgments_run_id_recommendation_runs'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_transfer_judgments')),
    )
    for col in ('hypothesis_key', 'paper_id', 'radar_id', 'run_id'):
        op.create_index(op.f(f'ix_transfer_judgments_{col}'), 'transfer_judgments', [col], unique=False)


def downgrade() -> None:
    op.drop_table('transfer_judgments')
