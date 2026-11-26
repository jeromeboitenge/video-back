"""Allow text and shape layers in the image editor."""
from alembic import op
import sqlalchemy as sa


revision = "0010_text_shape_layers"
down_revision = "0009_image_layer_masks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("project_image_layers") as batch:
        batch.add_column(sa.Column("layer_type", sa.String(length=16), nullable=False, server_default="image"))
        batch.add_column(sa.Column("properties", sa.JSON(), nullable=True))
        batch.alter_column("asset_id", existing_type=sa.String(length=100), nullable=True)


def downgrade() -> None:
    op.execute("DELETE FROM project_image_layers WHERE asset_id IS NULL")
    with op.batch_alter_table("project_image_layers") as batch:
        batch.alter_column("asset_id", existing_type=sa.String(length=100), nullable=False)
        batch.drop_column("properties")
        batch.drop_column("layer_type")
