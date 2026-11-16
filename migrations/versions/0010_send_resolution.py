"""Audited resolution of a denied key-only controlled test, without deleting sends."""
from alembic import op
import sqlalchemy as sa
revision='0010'
down_revision='0009'
branch_labels=None
depends_on=None

def upgrade():
    op.add_column('chat_events',sa.Column('api_authenticated',sa.Boolean(),nullable=False,server_default=sa.false()))
    op.create_table('send_resolutions',
        sa.Column('id',sa.Integer(),primary_key=True),
        sa.Column('attempt_id',sa.Integer(),sa.ForeignKey('send_attempts.id'),nullable=False,unique=True),
        sa.Column('evidence',sa.Text(),nullable=False),
        sa.Column('original_summary',sa.Text(),nullable=False),
        sa.Column('created_at',sa.DateTime(timezone=True),nullable=False))

def downgrade():
    op.drop_table('send_resolutions')
    op.drop_column('chat_events','api_authenticated')
