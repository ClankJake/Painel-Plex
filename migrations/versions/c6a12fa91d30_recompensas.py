"""Unicidade por conta e período, recompensa e índice incremental de mídia."""
from alembic import op
import sqlalchemy as sa

revision = 'c6a12fa91d30'
down_revision = 'b5e9af160c42'
branch_labels = depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    def add(table, column):
        if column.name not in {c['name'] for c in inspector.get_columns(table)}:
            op.add_column(table, column)

    table = 'unlocked_achievements'
    add(table, sa.Column('scope', sa.String(80), nullable=False, server_default='once'))
    add(table, sa.Column('origin', sa.String(24), nullable=False, server_default='legacy'))
    add(table, sa.Column('xp_event_id', sa.String(96)))
    constraints = inspector.get_unique_constraints(table)
    if not any(c['name'] == 'uq_achievement_scope' for c in constraints):
        # Bancos históricos usavam username. Uma troca de nome podia deixar
        # duas linhas da mesma conta. Preserve ambas sem criar direito a XP.
        bind.execute(sa.text("""
            UPDATE unlocked_achievements SET scope = 'legacy:' || id
            WHERE scope = 'once' AND id NOT IN (
                SELECT MIN(id) FROM unlocked_achievements
                WHERE scope = 'once' GROUP BY media_user_id, achievement_id
            )
        """))
        with op.batch_alter_table(table) as batch:
            for c in constraints:
                if c['column_names'] in (['username', 'achievement_id'], ['media_user_id', 'achievement_id']):
                    batch.drop_constraint(c['name'], type_='unique')
            batch.create_unique_constraint('uq_achievement_scope', ['media_user_id', 'achievement_id', 'scope'])
    # Completa a cadeia quando o nome antigo impediu uma inserção no P1.
    for category in ('movie_marathon', 'series_binger', 'weekend_warrior', 'time_traveler',
                     'director_fan', 'night_owl', 'pioneer', 'permanent'):
        for higher, lower in [('gold', 'silver'), ('silver', 'bronze')]:
            bind.execute(sa.text('''
                INSERT INTO unlocked_achievements
                    (media_user_id, username, achievement_id, unlocked_at, scope, origin)
                SELECT media_user_id, username, :lower, unlocked_at, 'once', 'reconciliation'
                FROM unlocked_achievements WHERE achievement_id = :higher AND scope = 'once'
                ON CONFLICT(media_user_id, achievement_id, scope) DO NOTHING
            '''), dict(lower=f'{category}_{lower}', higher=f'{category}_{higher}'))
    if 'ix_achievement_holders' not in {i['name'] for i in inspector.get_indexes(table)}:
        op.create_index('ix_achievement_holders', table, ['achievement_id', 'media_user_id'])
    add('user_profiles', sa.Column('achievement_preferences', sa.JSON()))
    add('achievement_states', sa.Column('server_key', sa.String(64)))
    if not inspector.has_table('achievement_metadata'):
        op.create_table('achievement_metadata',
            sa.Column('server_key', sa.String(64), primary_key=True),
            sa.Column('media_key', sa.String(128), primary_key=True),
            sa.Column('expires_at', sa.DateTime(), nullable=False),
            sa.Column('data', sa.JSON(), nullable=False))
        op.create_index('ix_achievement_metadata_expires_at', 'achievement_metadata', ['expires_at'])


def downgrade():
    raise RuntimeError('Restaure o backup para preservar os períodos e as recompensas.')
