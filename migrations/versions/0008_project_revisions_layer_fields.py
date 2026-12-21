"""Add project revisions for optimistic concurrency and persist mask/flip/paint layer fields."""
from alembic import op
import sqlalchemy as sa


revision = "0008_revisions_layer_fields"
down_revision = "0007_project_versions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("projects") as batch:
        batch.add_column(sa.Column("revision", sa.Integer(), nullable=False, server_default="1"))
    with op.batch_alter_table("project_image_layers") as batch:
        batch.add_column(sa.Column("mask", sa.String(length=16), nullable=False, server_default="none"))
        batch.add_column(sa.Column("flip_x", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("flip_y", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column("paint", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("project_image_layers") as batch:
        batch.drop_column("paint")
        batch.drop_column("flip_y")
        batch.drop_column("flip_x")
        batch.drop_column("mask")
    with op.batch_alter_table("projects") as batch:
        batch.drop_column("revision")
