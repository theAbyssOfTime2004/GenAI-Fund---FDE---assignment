"""Versioned message drafts with evidence snapshots and review decisions."""
from alembic import op
import sqlalchemy as sa

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('drafts',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('campaign_id', sa.Integer(), nullable=False),
        sa.Column('candidate_id', sa.String(30), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('evidence_snapshot', sa.Text(), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['campaign_id', 'candidate_id'],
                                ['campaign_candidates.campaign_id', 'campaign_candidates.candidate_id']),
        sa.UniqueConstraint('campaign_id', 'candidate_id', 'revision', name='uq_draft_revision'),
        sa.CheckConstraint("status IN ('draft', 'approved', 'rejected', 'superseded')", name='draft_status'))
    op.create_index('uq_current_draft', 'drafts', ['campaign_id', 'candidate_id'], unique=True,
                    sqlite_where=sa.text("status != 'superseded'"))


def downgrade():
    op.drop_table('drafts')
