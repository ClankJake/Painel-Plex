"""Separa encerramento administrativo inconclusivo de entrega e estorno."""

import sqlalchemy as sa
from alembic import op

revision = 'c50ae81f94d2'
down_revision = 'b724cf876e01'
branch_labels = depends_on = None

TABLE = 'reward_redemptions'
OLD = "status IN ('pending','processing','completed','failed','refunded','expired','manual_review')"
NEW = OLD[:-1] + ",'closed')"


def _replace(rule):
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_constraint('ck_reward_status', type_='check')
        batch.create_check_constraint('ck_reward_status', rule)


def upgrade():
    checks = sa.inspect(op.get_bind()).get_check_constraints(TABLE)
    if not any(c['name'] == 'ck_reward_status' and "'closed'" in c['sqltext'] for c in checks):
        _replace(NEW)


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM reward_redemptions WHERE status='closed' LIMIT 1")).first():
        raise RuntimeError('Há decisões administrativas que a versão anterior não representa.')
    _replace(OLD)
