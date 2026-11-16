"""Allow an operator-approved 'first_outreach' contact basis for normal campaigns."""
from alembic import op
import sqlalchemy as sa

revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None

OLD = "status IN ('unknown', 'consented', 'opted_out', 'already_contacted')"
NEW = "status IN ('unknown', 'consented', 'first_outreach', 'opted_out', 'already_contacted')"


def _table(check):
    # SQLite cannot alter a CHECK constraint in place; batch mode recreates the table
    # from this exact definition (the one created by migration 0004).
    return sa.Table('contact_permissions', sa.MetaData(),
        sa.Column('sender_id', sa.String(30), primary_key=True),
        sa.Column('recipient_id', sa.String(30), sa.ForeignKey('candidates.id'), primary_key=True),
        sa.Column('status', sa.String(30), nullable=False),
        sa.Column('evidence', sa.Text(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(check, name='permission_status'))


def upgrade():
    with op.batch_alter_table('contact_permissions', copy_from=_table(OLD), recreate='always') as batch:
        batch.drop_constraint('permission_status', type_='check')
        batch.create_check_constraint('permission_status', NEW)


def downgrade():
    op.execute("UPDATE contact_permissions SET status = 'unknown' WHERE status = 'first_outreach'")
    with op.batch_alter_table('contact_permissions', copy_from=_table(NEW), recreate='always') as batch:
        batch.drop_constraint('permission_status', type_='check')
        batch.create_check_constraint('permission_status', OLD)
