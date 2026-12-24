# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Add files_trashed_at (images, galleries) and images.processing_attempts; expiry dates last all day

- files_trashed_at: when the files of a deleted photo/gallery were moved into the trash. Empty on a
  deleted row = still to be moved, so photos deleted before this upgrade are cleared on first start.
- processing_attempts: how often rendering a photo was started. Photos interrupted by a restart are
  picked up again; the counter stops one that takes the process down with it.

Until now a restart marked photos that were still being rendered as failed for good. Give every
failed photo one more try (attempts = 2 of 3, so a crash on it doesn't repeat).

The settings dialog used to store an expiry date as the first moment of that day (midnight UTC), which
closed the gallery on the very day it was meant to last until. Move those to 21:59:59 UTC of that day:
late evening in Europe, afternoon in America. For new ones the dialog stores the end of the day in the
photographer's own time zone.

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-24
"""
from alembic import op
import sqlalchemy as sa

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("galleries") as batch:
        batch.add_column(sa.Column("files_trashed_at", sa.DateTime(timezone=True), nullable=True))
    with op.batch_alter_table("images") as batch:
        batch.add_column(sa.Column("files_trashed_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("processing_attempts", sa.Integer(), nullable=False, server_default="0"))
    op.execute(
        "UPDATE images SET processing_status = 'pending', processing_attempts = 2 "
        "WHERE processing_status = 'error' AND deleted_at IS NULL"
    )
    op.execute(
        "UPDATE galleries SET expires_at = date(expires_at) || ' 21:59:59.000000' "
        "WHERE time(expires_at) = '00:00:00'"
    )


def downgrade() -> None:
    with op.batch_alter_table("images") as batch:
        batch.drop_column("processing_attempts")
        batch.drop_column("files_trashed_at")
    with op.batch_alter_table("galleries") as batch:
        batch.drop_column("files_trashed_at")
