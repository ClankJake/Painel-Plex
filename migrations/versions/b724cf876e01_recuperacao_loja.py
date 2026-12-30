"""Evidências de entrega e revisão de resgates da loja."""
import sqlalchemy as sa
from alembic import op

revision = 'b724cf876e01'
down_revision = 'a47b820cd135'
branch_labels = depends_on = None

OLD = "status IN ('pending','processing','completed','failed','refunded','expired')"
NEW = OLD[:-1] + ",'manual_review')"
TABLE = 'reward_redemptions'
FIELDS = dict(delivered_at=sa.DateTime(), last_attempt=sa.DateTime(), recovery_started=sa.DateTime(),
              last_error=sa.String(200), review_reason=sa.String(200), resolved_by=sa.String(64))


def upgrade():
    bind = op.get_bind()
    # Instalações criadas por create_all já podem ter a estrutura final.
    if 'revision' in {c['name'] for c in sa.inspect(bind).get_columns(TABLE)}:
        return
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_constraint('ck_reward_status', type_='check')
        batch.create_check_constraint('ck_reward_status', NEW)
        for name, kind in FIELDS.items():
            batch.add_column(sa.Column(name, kind))
        batch.add_column(sa.Column('revision', sa.Integer, nullable=False, server_default='1'))
    # O sistema antigo não distinguia desbloqueio confirmado de prazo ultrapassado.
    table = sa.table(TABLE, *(sa.column(k) for k in ('id', 'status', 'reward_type', 'next_attempt',
                     'review_reason')), sa.column('redemption_details', sa.JSON))
    query = sa.select(table).where(sa.or_(table.c.status.in_(['pending', 'processing', 'failed']),
        sa.and_(table.c.status == 'completed', table.c.reward_type == 'extra_days')))
    for row in bind.execute(query).mappings().all():
        details = row['redemption_details'] or {}
        if row['status'] == 'completed' and details.get('unblock') is False:
            continue
        bind.execute(table.update().where(table.c.id == row['id']).values(
            status='manual_review', next_attempt=None, review_reason='Entrega anterior sem confirmação verificável.',
            redemption_details=dict(details, uncertain=True, legacy=True)))


def downgrade():
    if op.get_bind().execute(sa.text('SELECT 1 FROM reward_redemptions LIMIT 1')).first():
        raise RuntimeError('Restaure o backup para preservar o histórico de entrega da loja.')
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_constraint('ck_reward_status', type_='check')
        batch.create_check_constraint('ck_reward_status', OLD)
        for field in (*FIELDS, 'revision'):
            batch.drop_column(field)
