"""Diagnósticos independentes dos créditos e entregas individuais de XP."""
from alembic import op
import sqlalchemy as sa

revision = 'efd78d21b513'
down_revision = '6ba97fde20ac'
branch_labels = depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())

    def user(primary=False):
        return sa.Column('media_user_id', sa.String(64), sa.ForeignKey(
            'user_profiles.media_user_id', onupdate='CASCADE', ondelete='CASCADE'),
            primary_key=primary, nullable=False)

    if not inspector.has_table('xp_sync_status'):
        op.create_table('xp_sync_status', user(True),
            sa.Column('token', sa.String(32), nullable=False),
            sa.Column('attempted_at', sa.DateTime(), nullable=False),
            sa.Column('state', sa.String(24), nullable=False),
            sa.Column('source', sa.String(32)),
            sa.Column('code', sa.String(40)),
            sa.Column('failures', sa.Integer(), nullable=False),
            sa.Column('counters', sa.JSON()))
    if not inspector.has_table('xp_deliveries'):
        op.create_table('xp_deliveries', user(),
            sa.Column('id', sa.String(64), primary_key=True),
            sa.Column('task_id', sa.String(36), nullable=False),
            sa.Column('kind', sa.String(20), nullable=False),
            sa.Column('channel', sa.String(16), nullable=False),
            sa.Column('status', sa.String(16), nullable=False),
            sa.Column('attempts', sa.Integer(), nullable=False),
            sa.Column('last_attempt', sa.DateTime()),
            sa.Column('next_attempt', sa.DateTime()),
            sa.Column('message', sa.Text()))
    for name, table, keys in [
            ('ix_xp_sync_status_state', 'xp_sync_status', ['state']),
            ('ix_xp_deliveries_task_id', 'xp_deliveries', ['task_id']),
            ('ix_xp_delivery_due', 'xp_deliveries', ['status', 'next_attempt'])]:
        if name not in {x['name'] for x in inspector.get_indexes(table)}:
            op.create_index(name, table, keys)


def downgrade():
    raise RuntimeError('Restaure o backup para preservar o histórico de entregas.')
