"""Guarda o prazo e a fila de conferência final das temporadas de XP."""
from alembic import op
import sqlalchemy as sa

revision = 'd38e9c610fb2'
down_revision = '924cf02a1d71'
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    existing = {c['name'] for c in inspector.get_columns('xp_seasons')}
    for name, kind in [('final_sync_at', sa.DateTime()), ('forced_pending', sa.Integer()),
                       ('closing_levels', sa.JSON())]:
        if name not in existing:
            op.add_column('xp_seasons', sa.Column(name, kind, nullable=True))
    if not inspector.has_table('xp_closing_sync'):
        op.create_table(
            'xp_closing_sync',
            sa.Column('season_id', sa.Integer(), sa.ForeignKey('xp_seasons.id'), primary_key=True),
            sa.Column('media_user_id', sa.String(64), sa.ForeignKey(
                'user_profiles.media_user_id', onupdate='CASCADE', ondelete='CASCADE'), primary_key=True),
            sa.Column('next_attempt', sa.DateTime(), nullable=False),
            sa.Column('attempts', sa.Integer(), nullable=False),
            sa.Column('failure', sa.String(80)),
        )
    if 'ix_xp_closing_due' not in {i['name'] for i in inspector.get_indexes('xp_closing_sync')}:
        op.create_index('ix_xp_closing_due', 'xp_closing_sync', ['next_attempt', 'season_id'])


def downgrade():
    raise RuntimeError('Restaure o backup anterior para preservar os fechamentos pendentes.')
