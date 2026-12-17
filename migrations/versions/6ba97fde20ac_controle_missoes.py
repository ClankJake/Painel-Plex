"""Última conferência bem-sucedida das missões, independente do histórico externo."""
from alembic import op
import sqlalchemy as sa

revision = '6ba97fde20ac'
down_revision = 'd38e9c610fb2'
branch_labels = depends_on = None


def upgrade():
    existing = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('xp_accounts')}
    if 'missions_through' not in existing:
        op.add_column('xp_accounts', sa.Column('missions_through', sa.DateTime(), nullable=True))


def downgrade():
    raise RuntimeError('Restaure o backup anterior para preservar o controle de missões.')
