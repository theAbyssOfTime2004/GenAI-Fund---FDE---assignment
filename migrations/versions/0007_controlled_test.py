"""Explicit owned test recipients and separately reserved controlled follow-up tests."""
from alembic import op
import sqlalchemy as sa

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('campaigns', sa.Column('is_controlled_test', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('campaigns', sa.Column('test_recipient_id', sa.String(30), nullable=True))
    op.add_column('campaigns', sa.Column('test_attestation', sa.Text(), nullable=False, server_default=''))
    op.add_column('send_attempts', sa.Column('is_controlled_test', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table('controlled_test_sends',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('sender_id', sa.String(30), nullable=False),
        sa.Column('recipient_id', sa.String(30), sa.ForeignKey('candidates.id'), nullable=False),
        sa.Column('campaign_id', sa.Integer(), sa.ForeignKey('campaigns.id'), nullable=False),
        sa.Column('draft_id', sa.Integer(), sa.ForeignKey('drafts.id'), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('body_digest', sa.String(64), nullable=False),
        sa.Column('payload', sa.Text(), nullable=False),
        sa.Column('message_id', sa.String(100), nullable=False),
        sa.Column('permission_snapshot', sa.Text(), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('sender_id', 'recipient_id', 'draft_id', name='uq_test_revision'),
        sa.UniqueConstraint('sender_id', 'recipient_id', 'body_digest', name='uq_test_body'),
        sa.CheckConstraint("status IN ('unknown', 'accepted', 'blocked')", name='controlled_send_status'))


def downgrade():
    op.drop_table('controlled_test_sends')
    op.drop_column('send_attempts', 'is_controlled_test')
    for column in ('test_attestation', 'test_recipient_id', 'is_controlled_test'):
        op.drop_column('campaigns', column)
