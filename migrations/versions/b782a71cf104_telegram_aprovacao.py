"""Controle de reenvios e aprovação de uso único."""
from alembic import op
import sqlalchemy as sa

revision = 'b782a71cf104'
down_revision = 'ef54c3aa31bf'
branch_labels = depends_on = None

tabela = 'telegram_vinculos'
indice = 'ix_telegram_vinculos_aprovacao'


def upgrade():
    inspector = sa.inspect(op.get_bind())
    existentes = {c['name'] for c in inspector.get_columns(tabela)}
    for nome, tipo in [('aprovacao', sa.String(64)), ('enviada_em', sa.DateTime()), ('falha_envio', sa.Boolean())]:
        if nome not in existentes:
            op.add_column(tabela, sa.Column(nome, tipo))
    if indice not in {i['name'] for i in inspector.get_indexes(tabela)}:
        op.create_index(indice, tabela, ['aprovacao'], unique=True)


def downgrade():
    op.drop_index(indice, table_name=tabela)
    with op.batch_alter_table(tabela) as batch:
        for nome in ('aprovacao', 'enviada_em', 'falha_envio'):
            batch.drop_column(nome)
