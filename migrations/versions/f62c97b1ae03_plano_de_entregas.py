"""Plano autorizado, vagas globais, limites e metadados sem reconstruir tasks."""
import sqlalchemy as sa
from alembic import op

revision = 'f62c97b1ae03'
down_revision = 'c731ba2de045'
branch_labels = depends_on = None

NOVAS = {
    'bulk_campaigns': {'slot': sa.Integer, 'next_at': sa.DateTime},
    'bulk_deliveries': {'attempts': sa.Integer, 'attempted_at': sa.DateTime, 'reason': sa.String(32)},
}


def upgrade():
    inspector = sa.inspect(op.get_bind())
    for tabela, colunas in NOVAS.items():
        atuais = {c['name'] for c in inspector.get_columns(tabela)}
        for nome, tipo in colunas.items():
            if nome not in atuais:
                op.add_column(tabela, sa.Column(nome, tipo, nullable=True))
    existentes = {i['name'] for i in inspector.get_indexes('bulk_campaigns')}
    for nome in ('slot', 'next_at'):
        indice = 'ix_bulk_campaigns_' + nome
        if indice not in existentes:
            op.create_index(indice, 'bulk_campaigns', [nome], unique=nome == 'slot')
    if not inspector.has_table('bulk_targets'):
        op.create_table('bulk_targets',
            sa.Column('task_id', sa.String(36), sa.ForeignKey('bulk_campaigns.task_id', ondelete='CASCADE'),
                      primary_key=True),
            sa.Column('media_user_id', sa.String(64), primary_key=True),
            sa.Column('channel', sa.String(16), primary_key=True),
            sa.Column('destination', sa.String(64), nullable=False),
            sa.Column('child', sa.String(36)))
    if not inspector.has_table('bulk_providers'):
        op.create_table('bulk_providers',
            sa.Column('channel', sa.String(16), primary_key=True),
            sa.Column('owner', sa.String(36)),
            sa.Column('expires_at', sa.DateTime()),
            sa.Column('next_at', sa.DateTime()))


def downgrade():
    op.drop_table('bulk_providers')
    op.drop_table('bulk_targets')
    for nome in ('slot', 'next_at'):
        op.drop_index('ix_bulk_campaigns_' + nome, table_name='bulk_campaigns')
    for tabela, colunas in reversed(list(NOVAS.items())):
        for nome in colunas:
            op.drop_column(tabela, nome)
