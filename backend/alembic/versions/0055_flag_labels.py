# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Add flag_labels and flag_legend_enabled to app_settings (own names for the color flags, and
whether clients see a legend of them above the photos)

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-29
"""
from alembic import op
import sqlalchemy as sa

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("app_settings") as batch:
        batch.add_column(sa.Column("flag_labels", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("flag_legend_enabled", sa.Boolean(), nullable=False, server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("app_settings") as batch:
        batch.drop_column("flag_legend_enabled")
        batch.drop_column("flag_labels")
