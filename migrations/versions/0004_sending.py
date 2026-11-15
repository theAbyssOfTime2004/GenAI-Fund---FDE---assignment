"""Recipient permission audit and durable cross-campaign send attempts."""
from alembic import op
import sqlalchemy as sa

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('contact_permissions',
        sa.Column('sender_id', sa.String(30), primary_key=True),
        sa.Column('recipient_id', sa.String(30), sa.ForeignKey('candidates.id'), primary_key=True),
        sa.Column('status', sa.String(30), nullable=False),
        sa.Column('evidence', sa.Text(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('unknown', 'consented', 'opted_out', 'already_contacted')", name='permission_status'))
    op.create_table('permission_events',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('sender_id', sa.String(30), nullable=False),
        sa.Column('recipient_id', sa.String(30), sa.ForeignKey('candidates.id'), nullable=False),
        sa.Column('status', sa.String(30), nullable=False),
        sa.Column('evidence', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False))
    op.create_table('send_attempts',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('sender_id', sa.String(30), nullable=False),
        sa.Column('recipient_id', sa.String(30), sa.ForeignKey('candidates.id'), nullable=False),
        sa.Column('draft_id', sa.Integer(), sa.ForeignKey('drafts.id'), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('payload', sa.Text(), nullable=False),
        sa.Column('message_id', sa.String(100), nullable=False),
        sa.Column('permission_snapshot', sa.Text(), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('sender_id', 'recipient_id', name='uq_outreach_recipient'),
        sa.CheckConstraint("status IN ('unknown', 'accepted', 'blocked')", name='send_status'))


def downgrade():
    for table in ('send_attempts', 'permission_events', 'contact_permissions'):
        op.drop_table(table)
