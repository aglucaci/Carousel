"""Per-user API tokens and radar membership (plan task 38).

Existing radars stay with the existing ``local`` user, who becomes their owner.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-16
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0013'
down_revision: Union[str, None] = '0012'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'user_tokens',
        sa.Column('id', sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column('user_id', sa.Text(), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_user_tokens_user_id_users'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_user_tokens')),
        sa.UniqueConstraint('token_hash', name=op.f('uq_user_tokens_token_hash')),
    )
    op.create_index(op.f('ix_user_tokens_user_id'), 'user_tokens', ['user_id'], unique=False)
    op.create_table(
        'radar_members',
        sa.Column('radar_id', sa.Text(), nullable=False),
        sa.Column('user_id', sa.Text(), nullable=False),
        sa.Column('role', sa.String(length=16), nullable=False),
        sa.Column('added_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("role IN ('viewer', 'editor', 'owner')", name=op.f('ck_radar_members_role')),
        sa.ForeignKeyConstraint(['radar_id'], ['radars.id'], name=op.f('fk_radar_members_radar_id_radars'), ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_radar_members_user_id_users'), ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('radar_id', 'user_id', name=op.f('pk_radar_members')),
    )
    op.create_index(op.f('ix_radar_members_user_id'), 'radar_members', ['user_id'], unique=False)
    op.execute("INSERT INTO users (id) SELECT 'local' WHERE EXISTS (SELECT 1 FROM radars) ON CONFLICT DO NOTHING")
    op.execute("INSERT INTO radar_members (radar_id, user_id, role) SELECT id, 'local', 'owner' FROM radars")


def downgrade() -> None:
    op.drop_table('radar_members')
    op.drop_table('user_tokens')
