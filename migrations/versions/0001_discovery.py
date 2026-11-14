"""Campaigns, globally identified candidates, evidence and discovery history."""
from alembic import op
import sqlalchemy as sa

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('campaigns',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('name', sa.String(100), nullable=False),
        sa.Column('segment', sa.Text(), nullable=False),
        sa.Column('source_type', sa.String(20), nullable=False),
        sa.Column('source_value', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("source_type IN ('topic', 'seeds')", name='campaign_source_type'))
    op.create_table('candidates',
        sa.Column('id', sa.String(30), primary_key=True),
        sa.Column('username', sa.String(30), nullable=False),
        sa.Column('name', sa.String(200), nullable=False),
        sa.Column('bio', sa.Text(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False))
    op.create_table('campaign_candidates',
        sa.Column('campaign_id', sa.Integer(), sa.ForeignKey('campaigns.id'), primary_key=True),
        sa.Column('candidate_id', sa.String(30), sa.ForeignKey('candidates.id'), primary_key=True),
        sa.Column('assessment', sa.String(40), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('review_state', sa.String(20), nullable=False),
        sa.CheckConstraint("review_state IN ('unreviewed', 'shortlisted', 'dismissed')", name='candidate_review_state'))
    op.create_table('evidence',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('campaign_id', sa.Integer(), sa.ForeignKey('campaigns.id'), nullable=False),
        sa.Column('candidate_id', sa.String(30), sa.ForeignKey('candidates.id'), nullable=False),
        sa.Column('post_id', sa.String(30), nullable=False),
        sa.Column('text', sa.Text(), nullable=False),
        sa.Column('posted_at', sa.String(40), nullable=False),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('campaign_id', 'candidate_id', 'post_id', name='uq_campaign_post'))
    op.create_table('discovery_runs',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('campaign_id', sa.Integer(), sa.ForeignKey('campaigns.id'), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('resources_read', sa.Integer(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False))

    op.create_index('uq_running_discovery', 'discovery_runs', ['campaign_id'], unique=True,
                    sqlite_where=sa.text("status = 'running'"))


def downgrade():
    for table in ('discovery_runs', 'evidence', 'campaign_candidates', 'candidates', 'campaigns'):
        op.drop_table(table)
