"""X profile location and the AI's judgment of it against the campaign audience."""
from alembic import op
import sqlalchemy as sa

revision = '0014'
down_revision = '0013'
branch_labels = None
depends_on = None


def upgrade():
    # Plain ADD COLUMN, as in 0013: batch mode cannot rebuild tables that others reference.
    op.add_column('candidates', sa.Column('location', sa.String(200), nullable=False, server_default=''))
    op.add_column('campaign_candidates', sa.Column('location_fit', sa.String(20), nullable=True))


def downgrade():
    with op.batch_alter_table('campaign_candidates') as batch:
        batch.drop_column('location_fit')
    with op.batch_alter_table('candidates') as batch:
        batch.drop_column('location')
