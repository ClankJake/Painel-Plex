"""Marcadores, evidências e regras de desbloqueio das conquistas."""
from alembic import op
import sqlalchemy as sa

revision = 'b5e9af160c42'
down_revision = 'efd78d21b513'
branch_labels = depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())

    def user():
        return sa.Column('media_user_id', sa.String(64), sa.ForeignKey(
            'user_profiles.media_user_id', onupdate='CASCADE', ondelete='CASCADE'),
            primary_key=True, nullable=False)

    if not inspector.has_table('achievement_states'):
        op.create_table('achievement_states', user(),
                        sa.Column('source', sa.String(32), nullable=False),
                        sa.Column('through', sa.DateTime(), nullable=False),
                        sa.Column('reviewed_at', sa.DateTime(), nullable=False),
                        sa.Column('progress', sa.JSON(), nullable=False))
    if not inspector.has_table('achievement_plays'):
        op.create_table('achievement_plays', user(),
                        sa.Column('event_id', sa.String(96), primary_key=True),
                        sa.Column('started', sa.BigInteger(), nullable=False),
                        sa.Column('evidence', sa.JSON(), nullable=False))
    if 'ix_achievement_user_start' not in {i['name'] for i in inspector.get_indexes('achievement_plays')}:
        op.create_index('ix_achievement_user_start', 'achievement_plays', ['media_user_id', 'started'])
    if 'criteria' not in {c['name'] for c in inspector.get_columns('unlocked_achievements')}:
        op.add_column('unlocked_achievements', sa.Column('criteria', sa.JSON()))

    # Completa primeiro a Prata. Assim o Bronze herda a data da primeira
    # medalha superior sem substituir nenhuma data ou disparar notificações.
    # Em bases com a restrição antiga por nome, uma conta renomeada
    # pode colidir com outra. A revisão seguinte completa esses casos por ID.
    for category in ('movie_marathon', 'series_binger', 'time_traveler',
                     'director_fan', 'night_owl', 'pioneer', 'permanent'):
        for higher, lower in [('gold', 'silver'), ('silver', 'bronze')]:
            op.get_bind().execute(sa.text("""
                INSERT INTO unlocked_achievements (media_user_id, username, achievement_id, unlocked_at)
                SELECT a.media_user_id, a.username, :lower, a.unlocked_at
                FROM unlocked_achievements a WHERE a.achievement_id = :higher
                AND NOT EXISTS (SELECT 1 FROM unlocked_achievements b
                                WHERE b.media_user_id = a.media_user_id AND b.achievement_id = :lower)
                ON CONFLICT DO NOTHING
            """), dict(lower=f'{category}_{lower}', higher=f'{category}_{higher}'))


def downgrade():
    raise RuntimeError('Restaure o backup para preservar o histórico de conquistas.')
