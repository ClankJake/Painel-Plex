"""Reserva antes da comunicação bancária e retomada pelo titular."""

import sqlalchemy as sa
from alembic import op

revision = 'd3b2174fa900'
down_revision = 'c50ae81f94d2'
branch_labels = depends_on = None

TABLE = 'pix_payments'
OLD = "status IN ('ATIVA','PROCESSANDO','CONCLUIDA','FALHOU','REVERTIDO')"
NEW = OLD[:-1] + ",'EXPIRADA','CANCELADA')"
COLUMNS = {'operation_id': sa.String(32), 'request_key': sa.String(64),
           'pix_code': sa.Text(), 'expires_at': sa.String(), 'original_cents': sa.Integer()}
INDEXES = ('operation_id', 'request_key')


def upgrade():
    inspector = sa.inspect(op.get_bind())
    existing = {c['name'] for c in inspector.get_columns(TABLE)}
    checks = inspector.get_check_constraints(TABLE)
    with op.batch_alter_table(TABLE) as batch:
        for name, kind in COLUMNS.items():
            if name not in existing:
                batch.add_column(sa.Column(name, kind, nullable=True))
        if not any(c['name'] == 'ck_pix_payments_status' and 'EXPIRADA' in c['sqltext'] for c in checks):
            batch.drop_constraint('ck_pix_payments_status', type_='check')
            batch.create_check_constraint('ck_pix_payments_status', NEW)
    indexes = {i['name'] for i in sa.inspect(op.get_bind()).get_indexes(TABLE)}
    for column in INDEXES:
        name = f'ix_pix_payments_{column}'
        if name not in indexes:
            op.create_index(name, TABLE, [column], unique=True)


def downgrade():
    if op.get_bind().execute(sa.text(
            "SELECT 1 FROM pix_payments WHERE status IN ('EXPIRADA','CANCELADA') "
            "OR (operation_id IS NOT NULL AND status IN ('ATIVA','PROCESSANDO')) LIMIT 1")).first():
        raise RuntimeError('Há cobranças que a versão anterior não consegue representar ou recuperar.')
    with op.batch_alter_table(TABLE) as batch:
        for column in INDEXES:
            batch.drop_index(f'ix_pix_payments_{column}')
        for name in COLUMNS:
            batch.drop_column(name)
        batch.drop_constraint('ck_pix_payments_status', type_='check')
        batch.create_check_constraint('ck_pix_payments_status', OLD)
