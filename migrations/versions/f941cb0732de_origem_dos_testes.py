"""Guarda a origem dos convites de teste e preserva o histórico do Telegram."""
from alembic import op
import sqlalchemy as sa

revision = 'f941cb0732de'
down_revision = 'e8d5ac91f230'
branch_labels = None
depends_on = None


def upgrade():
    tabela = 'invitations'
    insp = sa.inspect(op.get_bind())
    if 'origem_autoatendimento' not in {col['name'] for col in insp.get_columns(tabela)}:
        op.add_column(tabela, sa.Column('origem_autoatendimento', sa.String(), nullable=True))
    op.execute("""UPDATE invitations SET origem_autoatendimento = 'telegram:' || telegram_id
                 WHERE origem_autoatendimento IS NULL AND telegram_id IS NOT NULL
                   AND note = 'Autoatendimento no Telegram'""")
    existentes = {idx['name'] for idx in insp.get_indexes(tabela)}
    for nome, colunas in [('ix_invitations_auto_origem_data', ['origem_autoatendimento', 'created_at']),
                          ('ix_invitations_auto_data', ['created_at'])]:
        if nome not in existentes:
            op.create_index(nome, tabela, colunas, sqlite_where=sa.text('origem_autoatendimento IS NOT NULL'))


def downgrade():
    with op.batch_alter_table('invitations') as tabela:
        tabela.drop_index('ix_invitations_auto_origem_data')
        tabela.drop_index('ix_invitations_auto_data')
        tabela.drop_column('origem_autoatendimento')
