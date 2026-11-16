"""Durable new-conversation key registration, without raw key storage."""
from alembic import op
import sqlalchemy as sa

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('conversation_setups',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('sender_id', sa.String(30), nullable=False),
        sa.Column('recipient_id', sa.String(30), sa.ForeignKey('candidates.id'), nullable=False),
        sa.Column('attempt_id', sa.Integer(), sa.ForeignKey('send_attempts.id'), nullable=False, unique=True),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('payload', sa.Text(), nullable=False),
        sa.Column('conversation_id', sa.String(100), nullable=False),
        sa.Column('sequence_id', sa.String(100), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('sender_id', 'recipient_id', name='uq_conversation_setup'),
        sa.CheckConstraint("status IN ('prepared', 'unknown', 'accepted', 'blocked')", name='setup_status'))


def downgrade():
    op.drop_table('conversation_setups')
