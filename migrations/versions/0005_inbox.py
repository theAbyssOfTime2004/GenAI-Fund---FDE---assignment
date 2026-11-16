"""Private conversation events, bounded sync cursors and sync audit."""
from alembic import op
import sqlalchemy as sa

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('conversations',
        sa.Column('sender_id', sa.String(30), primary_key=True),
        sa.Column('recipient_id', sa.String(30), sa.ForeignKey('candidates.id'), primary_key=True),
        sa.Column('next_token', sa.Text(), nullable=True),
        sa.Column('seen_tokens', sa.Text(), nullable=False),
        sa.Column('sync_status', sa.String(30), nullable=False),
        sa.Column('last_synced_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table('chat_events',
        sa.Column('sender_id', sa.String(30), primary_key=True),
        sa.Column('recipient_id', sa.String(30), primary_key=True),
        sa.Column('event_id', sa.String(100), primary_key=True),
        sa.Column('event_type', sa.String(60), nullable=False),
        sa.Column('author_id', sa.String(30), nullable=False),
        sa.Column('message_id', sa.String(100), nullable=False),
        sa.Column('verified', sa.Boolean(), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('occurred_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('observed_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['sender_id', 'recipient_id'], ['conversations.sender_id', 'conversations.recipient_id']))
    op.create_table('sync_runs',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('sender_id', sa.String(30), nullable=False),
        sa.Column('recipient_id', sa.String(30), nullable=False),
        sa.Column('mode', sa.String(20), nullable=False),
        sa.Column('status', sa.String(30), nullable=False),
        sa.Column('pages_read', sa.Integer(), nullable=False),
        sa.Column('events_added', sa.Integer(), nullable=False),
        sa.Column('summary', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['sender_id', 'recipient_id'], ['conversations.sender_id', 'conversations.recipient_id']))
    op.create_index('uq_running_sync', 'sync_runs', ['sender_id', 'recipient_id'], unique=True,
                    sqlite_where=sa.text("status = 'running'"))


def downgrade():
    for table in ('sync_runs', 'chat_events', 'conversations'):
        op.drop_table(table)
