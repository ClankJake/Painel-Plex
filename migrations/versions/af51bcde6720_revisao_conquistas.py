"""Controle incremental, retenção opcional e bloqueios de medalhas."""
from alembic import op
import sqlalchemy as sa

revision = 'af51bcde6720'
down_revision = 'd81fe447a630'
branch_labels = depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    for table, column in (
        ('achievement_states', sa.Column('checked_at', sa.DateTime())),
        ('achievement_states', sa.Column('policy_hash', sa.String(64))),
        ('achievement_plays', sa.Column('archived', sa.Boolean(), nullable=False, server_default=sa.false())),
    ):
        if column.name not in {c['name'] for c in inspector.get_columns(table)}:
            op.add_column(table, column)


def downgrade():
    raise RuntimeError('Restaure o backup para preservar os bloqueios e as evidências.')
