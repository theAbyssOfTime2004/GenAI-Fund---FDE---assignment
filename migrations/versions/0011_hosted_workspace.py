"""Hosted workspace: app login users, campaign goal and closing line."""
from alembic import op
import sqlalchemy as sa

revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('users',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('username', sa.String(60), nullable=False, unique=True),
        sa.Column('password_hash', sa.Text(), nullable=False),
        sa.Column('must_change_password', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column('failed_logins', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('locked_until', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False))
    with op.batch_alter_table('campaigns') as batch:
        batch.add_column(sa.Column('goal', sa.Text(), nullable=False, server_default=''))
        batch.add_column(sa.Column('call_to_action', sa.Text(), nullable=False, server_default=''))


def downgrade():
    with op.batch_alter_table('campaigns') as batch:
        batch.drop_column('call_to_action')
        batch.drop_column('goal')
    op.drop_table('users')
