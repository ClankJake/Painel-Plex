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

    if not inspector.has_table('achievement_blocks'):
        op.create_table('achievement_blocks',
            sa.Column('media_user_id', sa.String(64), sa.ForeignKey(
                'user_profiles.media_user_id', ondelete='CASCADE', onupdate='CASCADE'), primary_key=True),
            sa.Column('achievement_id', sa.String(), primary_key=True))
    # Antes desta revisão, revogar também proibia novas ocorrências.
    op.get_bind().execute(sa.text("""
        INSERT OR IGNORE INTO achievement_blocks (media_user_id, achievement_id)
        SELECT DISTINCT media_user_id, achievement_id FROM unlocked_achievements
        WHERE revoked_at IS NOT NULL
    """))


def downgrade():
    raise RuntimeError('Restaure o backup para preservar os bloqueios e as evidências.')
