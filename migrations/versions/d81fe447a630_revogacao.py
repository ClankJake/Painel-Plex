"""Revogação reversível, sem exclusão de medalhas ou débitos de XP."""
from alembic import op
import sqlalchemy as sa

revision = 'd81fe447a630'
down_revision = 'c6a12fa91d30'
branch_labels = None
depends_on = None


def upgrade():
    table = 'unlocked_achievements'
    columns = {col['name'] for col in sa.inspect(op.get_bind()).get_columns(table)}
    for col in (sa.Column('revoked_at', sa.DateTime()), sa.Column('revocation_reason', sa.String(500))):
        if col.name not in columns:
            op.add_column(table, col)


def downgrade():
    raise RuntimeError('Restaure o backup para preservar as revogações.')
