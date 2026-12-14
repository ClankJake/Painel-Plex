"""Reserva persistente por edição, canal e destinatário do boletim."""
from alembic import op
import sqlalchemy as sa

revision = '82bc175fde24'
down_revision = '71a4c92bc058'
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table('entregas_boletim'):
        op.create_table(
            'entregas_boletim',
            sa.Column('edicao', sa.String(8), primary_key=True),
            sa.Column('canal', sa.String(16), primary_key=True),
            sa.Column('destino', sa.String(64), primary_key=True),
            sa.Column('estado', sa.String(12), nullable=False),
            sa.Column('criado_em', sa.DateTime(), nullable=False),
        )


def downgrade():
    op.drop_table('entregas_boletim')
