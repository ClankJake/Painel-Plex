"""Preserva o saldo anterior sem inventar reproduções."""
from alembic import op
import sqlalchemy as sa
from datetime import datetime, timezone

revision = '182bb7ac39e1'
down_revision = '82bc175fde24'
branch_labels = depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table('xp_accounts'):
        op.create_table('xp_accounts',
            sa.Column('media_user_id', sa.String(length=64), nullable=False),
            sa.Column('remainder', sa.BigInteger(), nullable=False),
            sa.Column('lifetime_remainder', sa.BigInteger(), nullable=False),
            sa.Column('source', sa.String(length=32), nullable=True),
            sa.Column('cutoff', sa.Float(), nullable=True),
            sa.Column('synced_at', sa.DateTime(), nullable=True),
            sa.Column('failure', sa.String(length=80), nullable=True),
            sa.ForeignKeyConstraint(['media_user_id'], ['user_profiles.media_user_id'], onupdate='CASCADE', ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('media_user_id')
        )
    if not inspector.has_table('xp_events'):
        op.create_table('xp_events',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('media_user_id', sa.String(length=64), nullable=False),
            sa.Column('source', sa.String(length=32), nullable=False),
            sa.Column('event_id', sa.String(length=96), nullable=False),
            sa.Column('event_type', sa.String(length=24), nullable=False),
            sa.Column('rating_key', sa.String(length=128), nullable=True),
            sa.Column('title', sa.String(length=240), nullable=True),
            sa.Column('media_type', sa.String(length=24), nullable=True),
            sa.Column('watch_seconds', sa.Integer(), nullable=False),
            sa.Column('completed', sa.Boolean(), nullable=False),
            sa.Column('estimated', sa.Boolean(), nullable=False),
            sa.Column('base_units', sa.BigInteger(), nullable=False),
            sa.Column('bonus_units', sa.BigInteger(), nullable=False),
            sa.Column('total_units', sa.BigInteger(), nullable=False),
            sa.Column('season_units', sa.BigInteger(), nullable=False),
            sa.Column('season_id', sa.Integer(), nullable=True),
            sa.Column('occurred_at', sa.DateTime(), nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('rule_version', sa.String(length=64), nullable=False),
            sa.Column('reason', sa.String(length=300), nullable=True),
            sa.Column('details', sa.JSON(), nullable=True),
            sa.ForeignKeyConstraint(['media_user_id'], ['user_profiles.media_user_id'], onupdate='CASCADE', ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('media_user_id', 'event_id', name='uq_xp_event')
        )
    indices = {i['name'] for i in inspector.get_indexes('xp_events')}
    if 'ix_xp_date' not in indices:
        op.create_index('ix_xp_date', 'xp_events', ['occurred_at'], unique=False)
    if 'ix_xp_season_date' not in indices:
        op.create_index('ix_xp_season_date', 'xp_events', ['season_id', 'occurred_at'], unique=False)
    if 'ix_xp_user_date' not in indices:
        op.create_index('ix_xp_user_date', 'xp_events', ['media_user_id', 'occurred_at'], unique=False)
    if 'ix_xp_user_item' not in indices:
        op.create_index('ix_xp_user_item', 'xp_events', ['media_user_id', 'rating_key', 'occurred_at'], unique=False)
    agora = datetime.now(timezone.utc)
    op.get_bind().execute(sa.text("""
        INSERT INTO xp_accounts (media_user_id, remainder, lifetime_remainder, cutoff)
        SELECT media_user_id, 0, 0, COALESCE(NULLIF(xp_last_sync_at, 0), :ts)
        FROM user_profiles p WHERE (xp > 0 OR lifetime_xp > 0 OR xp_last_sync_at > 0)
        AND NOT EXISTS (SELECT 1 FROM xp_accounts a WHERE a.media_user_id = p.media_user_id)
    """), {'ts': agora.timestamp()})
    op.get_bind().execute(sa.text("""
        INSERT INTO xp_events (media_user_id, source, event_id, event_type, watch_seconds,
            completed, estimated, base_units, bonus_units, total_units, season_units,
            occurred_at, created_at, rule_version)
        SELECT media_user_id, 'migration', 'opening', 'opening', 0, false, false, 0, 0,
            CAST(lifetime_xp AS BIGINT)*60000000, CAST(xp AS BIGINT)*60000000, :now, :now, 'legacy'
        FROM user_profiles p WHERE (xp > 0 OR lifetime_xp > 0)
        AND NOT EXISTS (SELECT 1 FROM xp_events e WHERE e.media_user_id = p.media_user_id AND e.event_id='opening')
    """), {'now': agora.replace(tzinfo=None)})


def downgrade():
    raise RuntimeError('Restaure o backup anterior para preservar o histórico de XP.')
