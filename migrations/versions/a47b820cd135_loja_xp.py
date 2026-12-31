"""Loja de XP sem importação de saldos históricos."""
import sqlalchemy as sa
from alembic import op

revision = 'a47b820cd135'
down_revision = 'f62c97b1ae03'
branch_labels = depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if 'owner_id' not in {c['name'] for c in inspector.get_columns('coupons')}:
        op.add_column('coupons', sa.Column('owner_id', sa.String(64)))
    if not inspector.has_table('reward_items'):
        op.create_table('reward_items',
            sa.Column('id', sa.Integer, primary_key=True),
            sa.Column('name', sa.String(100), nullable=False),
            sa.Column('description', sa.String(500), nullable=False),
            sa.Column('icon', sa.String(16), nullable=False),
            sa.Column('reward_type', sa.String(24), nullable=False),
            sa.Column('payload', sa.JSON, nullable=False),
            sa.Column('cost_xp', sa.Integer, nullable=False),
            sa.Column('max_stock', sa.Integer),
            sa.Column('stock_used', sa.Integer, nullable=False),
            sa.Column('max_per_user', sa.Integer),
            sa.Column('limit_period', sa.String(12), nullable=False),
            sa.Column('cooldown_days', sa.Integer, nullable=False),
            sa.Column('sort_order', sa.Integer, nullable=False),
            sa.Column('is_active', sa.Boolean, nullable=False),
            sa.Column('version', sa.Integer, nullable=False),
            sa.Column('archived_at', sa.DateTime),
            sa.Column('created_at', sa.DateTime, nullable=False),
            sa.Column('updated_at', sa.DateTime, nullable=False),
            sa.CheckConstraint('cost_xp > 0 AND stock_used >= 0 AND (max_stock IS NULL OR stock_used <= max_stock)',
                               name='ck_reward_stock'))
    if not inspector.has_table('reward_redemptions'):
        op.create_table('reward_redemptions',
            sa.Column('id', sa.Integer, primary_key=True),
            sa.Column('user_id', sa.String(64), sa.ForeignKey('user_profiles.media_user_id', ondelete='SET NULL', onupdate='CASCADE')),
            sa.Column('reward_item_id', sa.Integer, sa.ForeignKey('reward_items.id'), nullable=False),
            sa.Column('idempotency_key', sa.String(128), nullable=False),
            sa.Column('snapshot', sa.JSON, nullable=False),
            sa.Column('reward_type', sa.String(24), nullable=False),
            sa.Column('cost_xp', sa.Integer, nullable=False),
            sa.Column('season_id', sa.Integer),
            sa.Column('status', sa.String(16), nullable=False),
            sa.Column('days', sa.Integer, nullable=False),
            sa.Column('coupon_id', sa.Integer, unique=True),
            sa.Column('redemption_details', sa.JSON, nullable=False),
            sa.Column('response', sa.JSON),
            sa.Column('next_attempt', sa.DateTime),
            sa.Column('attempts', sa.Integer, nullable=False),
            sa.Column('expires_at', sa.DateTime),
            sa.Column('reverted_at', sa.DateTime),
            sa.Column('created_at', sa.DateTime, nullable=False),
            sa.UniqueConstraint('user_id', 'idempotency_key', name='uq_reward_intent'),
            sa.CheckConstraint("status IN ('pending','processing','completed','failed','refunded','expired')",
                               name='ck_reward_status'))
        for name, cols in [('user_item', ['user_id', 'reward_item_id', 'created_at']),
                           ('expiry', ['status', 'expires_at']), ('due', ['next_attempt']), ('period', ['created_at'])]:
            op.create_index('ix_reward_' + name, 'reward_redemptions', cols)
    if not inspector.has_table('xp_store_entries'):
        op.create_table('xp_store_entries',
            sa.Column('id', sa.Integer, primary_key=True),
            sa.Column('user_id', sa.String(64), sa.ForeignKey('user_profiles.media_user_id', ondelete='SET NULL', onupdate='CASCADE')),
            sa.Column('event_id', sa.String(160), nullable=False),
            sa.Column('source', sa.String(24), nullable=False),
            sa.Column('units', sa.BigInteger, nullable=False),
            sa.Column('hundredths', sa.Integer, nullable=False),
            sa.Column('rate', sa.Integer),
            sa.Column('reason', sa.String(300)),
            sa.Column('created_at', sa.DateTime, nullable=False),
            sa.UniqueConstraint('user_id', 'event_id', name='uq_store_entry'))


def downgrade():
    # Uma versão antiga trataria qualquer cupom privado como público.
    bind = op.get_bind()
    for source in ('reward_redemptions', 'xp_store_entries', 'reward_items',
                   'coupons WHERE owner_id IS NOT NULL'):
        if bind.execute(sa.text(f'SELECT 1 FROM {source} LIMIT 1')).first():
            raise RuntimeError('Restaure o backup para preservar os saldos e os benefícios da loja.')
    op.drop_table('reward_redemptions')
    op.drop_table('xp_store_entries')
    op.drop_table('reward_items')
    op.drop_column('coupons', 'owner_id')
