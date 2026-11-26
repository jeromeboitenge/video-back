"""Persist non-destructive image layer masks."""
from alembic import op
import sqlalchemy as sa


revision = "0009_image_layer_masks"
down_revision = "0008_project_revision"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "project_image_layers",
        sa.Column("mask", sa.String(length=16), nullable=False, server_default="none"),
    )


def downgrade() -> None:
    op.drop_column("project_image_layers", "mask")
