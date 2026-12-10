"""Associa o remetente do WhatsApp ao convite emitido pelo autoatendimento."""
from alembic import op
import sqlalchemy as sa

revision = '71a4c92bc058'
down_revision = 'f941cb0732de'
branch_labels = None
depends_on = None


def upgrade():
    existentes = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('invitations')}
    for coluna in (sa.Column('whatsapp_numero', sa.String(15)), sa.Column('whatsapp_sessao_gowa', sa.String())):
        if coluna.name not in existentes:
            op.add_column('invitations', coluna)


def downgrade():
    with op.batch_alter_table('invitations') as tabela:
        tabela.drop_column('whatsapp_sessao_gowa')
        tabela.drop_column('whatsapp_numero')
