"""phase 5: human review of recommendations (approve / reject / defer, Match Drops, manual opportunities)

Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'opportunity_reviews',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('member_show_id', sa.String(40), nullable=False),
        sa.Column('kind', sa.String(10), nullable=False),
        sa.Column('target_id', sa.String(80), nullable=False),
        sa.Column('opportunity_id', sa.String(40)),
        sa.Column('status', sa.String(10), nullable=False, server_default='pending'),
        sa.Column('reason', sa.String(40)),
        sa.Column('note', sa.Text()),
        sa.Column('reviewer', sa.String(80)),
        sa.Column('decided_at', sa.DateTime()),
        sa.Column('deliver_at', sa.DateTime()),
        sa.Column('manual', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('manual_title', sa.String(200)),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('member_show_id', 'kind', 'target_id', name='uq_opp_review'),
    )
    op.create_index('ix_opp_review_status', 'opportunity_reviews', ['status'])


def downgrade() -> None:
    op.drop_index('ix_opp_review_status', 'opportunity_reviews')
    op.drop_table('opportunity_reviews')
