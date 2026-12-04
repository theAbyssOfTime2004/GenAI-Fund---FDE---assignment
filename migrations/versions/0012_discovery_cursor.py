"""Remember where topic search stopped, so Find more fetches the next page."""
from alembic import op
import sqlalchemy as sa

revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('campaigns') as batch:
        batch.add_column(sa.Column('discovery_cursor', sa.Text(), nullable=True))
        batch.add_column(sa.Column('discovery_cursor_query', sa.Text(), nullable=False, server_default=''))


def downgrade():
    with op.batch_alter_table('campaigns') as batch:
        batch.drop_column('discovery_cursor_query')
        batch.drop_column('discovery_cursor')
