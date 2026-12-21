"""Histórico e controle de execução, sem reconstruir tasks no SQLite."""
from alembic import op
import sqlalchemy as sa

revision = 'c731ba2de045'
down_revision = 'b782a71cf104'
branch_labels = depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table('bulk_campaigns'):
        op.create_table('bulk_campaigns',
            sa.Column('task_id', sa.String(36), sa.ForeignKey('tasks.id', ondelete='CASCADE'), primary_key=True),
            sa.Column('admin', sa.String(128)),
            sa.Column('parent_id', sa.String(36)),
            sa.Column('request_hash', sa.String(64)),
            sa.Column('audience', sa.String(16)),
            sa.Column('channels', sa.String(80)),
            sa.Column('status', sa.String(16), nullable=False),
            sa.Column('heartbeat', sa.DateTime()),
            sa.Column('owner', sa.String(36)),
            sa.Column('cancel_requested', sa.Boolean(), nullable=False),
            sa.Column('totals', sa.JSON(), nullable=False),
            sa.Column('retained', sa.Boolean(), nullable=False))
    if not inspector.has_table('bulk_deliveries'):
        op.create_table('bulk_deliveries',
            sa.Column('task_id', sa.String(36), sa.ForeignKey('bulk_campaigns.task_id', ondelete='CASCADE'),
                      primary_key=True),
            sa.Column('media_user_id', sa.String(64), primary_key=True),
            sa.Column('channel', sa.String(16), primary_key=True),
            sa.Column('status', sa.String(16), nullable=False),
            sa.Column('planned', sa.Integer(), nullable=False),
            sa.Column('retry_id', sa.String(36)))
    for table, name, keys in [
            *(('bulk_campaigns', 'ix_bulk_campaigns_' + k, [k]) for k in ('parent_id', 'status', 'heartbeat')),
            ('bulk_deliveries', 'ix_bulk_retry', ['task_id', 'status', 'retry_id'])]:
        if name not in {i['name'] for i in inspector.get_indexes(table)}:
            op.create_index(name, table, keys)


def downgrade():
    op.drop_table('bulk_deliveries')
    op.drop_table('bulk_campaigns')
