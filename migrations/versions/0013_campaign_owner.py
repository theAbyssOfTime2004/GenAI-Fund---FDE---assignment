"""Each campaign belongs to one app user in hosted mode."""
from alembic import op
import sqlalchemy as sa

revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None


def upgrade():
    # A plain ADD COLUMN: rebuilding 'campaigns' (batch mode) fails while other
    # tables reference it with foreign keys switched on.
    op.add_column('campaigns', sa.Column('user_id', sa.Integer(), nullable=True))
    op.create_index('ix_campaigns_user_id', 'campaigns', ['user_id'])
    # Campaigns made before this change go to the first app user (the app owner),
    # if there is one; the app also does this at start (see app.main).
    op.execute('UPDATE campaigns SET user_id = (SELECT MIN(id) FROM users) WHERE user_id IS NULL')


def downgrade():
    op.drop_index('ix_campaigns_user_id', 'campaigns')
    with op.batch_alter_table('campaigns') as batch:
        batch.drop_column('user_id')
