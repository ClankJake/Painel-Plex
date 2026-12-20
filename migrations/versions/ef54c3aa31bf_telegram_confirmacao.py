"""Autorizações de resgate e confirmação única do Telegram."""
from alembic import op
import sqlalchemy as sa

revision = 'ef54c3aa31bf'
down_revision = 'af51bcde6720'
branch_labels = depends_on = None

campos = {
    'invitations': {'origem_convite': sa.String(20)},
    'telegram_vinculos': {
        'consumido': sa.String(64), 'resgate': sa.String(64), 'esperado': sa.String(), 'confirmado_em': sa.DateTime(),
        'estado': sa.String(20), 'modo': sa.String(20),
    },
}


def upgrade():
    for tabela, colunas in campos.items():
        existentes = {c['name'] for c in sa.inspect(op.get_bind()).get_columns(tabela)}
        for nome, tipo in colunas.items():
            if nome not in existentes:
                op.add_column(tabela, sa.Column(nome, tipo))


def downgrade():
    for tabela, colunas in campos.items():
        with op.batch_alter_table(tabela) as batch:
            for nome in colunas:
                batch.drop_column(nome)
