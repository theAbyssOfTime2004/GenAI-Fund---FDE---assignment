"""Bounded AI generation attempts and provenance."""
from alembic import op
import sqlalchemy as sa

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('generation_runs',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('campaign_id', sa.Integer(), nullable=False),
        sa.Column('candidate_id', sa.String(30), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('model', sa.String(200), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('input_snapshot', sa.Text(), nullable=False),
        sa.Column('result_snapshot', sa.Text(), nullable=False),
        sa.Column('draft_id', sa.Integer(), sa.ForeignKey('drafts.id'), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['campaign_id', 'candidate_id'],
                                ['campaign_candidates.campaign_id', 'campaign_candidates.candidate_id']))
    op.create_index('uq_running_generation', 'generation_runs', ['campaign_id', 'candidate_id'],
                    unique=True, sqlite_where=sa.text("status = 'running'"))


def downgrade():
    op.drop_table('generation_runs')
