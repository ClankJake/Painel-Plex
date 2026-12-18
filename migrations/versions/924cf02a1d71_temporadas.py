"""Temporadas e classificação congelada no encerramento."""
from alembic import op
import sqlalchemy as sa

revision = '924cf02a1d71'
down_revision = '182bb7ac39e1'
branch_labels = depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table('xp_seasons'):
        op.create_table('xp_seasons',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('name', sa.String(length=100), nullable=False),
            sa.Column('start_date', sa.DateTime(), nullable=False),
            sa.Column('end_date', sa.DateTime(), nullable=True),
            sa.Column('status', sa.String(length=16), nullable=False),
            sa.Column('active', sa.Integer(), nullable=True),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('closed_at', sa.DateTime(), nullable=True),
            sa.Column('participants', sa.Integer(), nullable=False),
            sa.Column('rewards_processed', sa.Boolean(), nullable=False),
            sa.PrimaryKeyConstraint('id'),
            sa.UniqueConstraint('active'),
            sa.UniqueConstraint('start_date')
        )
    if not inspector.has_table('xp_results'):
        op.create_table('xp_results',
            sa.Column('season_id', sa.Integer(), nullable=False),
            sa.Column('media_user_id', sa.String(length=64), nullable=False),
            sa.Column('position', sa.Integer(), nullable=False),
            sa.Column('units', sa.BigInteger(), nullable=False),
            sa.Column('level', sa.JSON(), nullable=False),
            sa.Column('rewards', sa.JSON(), nullable=True),
            sa.ForeignKeyConstraint(['season_id'], ['xp_seasons.id'], ),
            sa.PrimaryKeyConstraint('season_id', 'media_user_id'),
            sa.UniqueConstraint('season_id', 'position', name='uq_xp_position')
        )


def downgrade():
    raise RuntimeError('Restaure o backup anterior para preservar as temporadas.')
