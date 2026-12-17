# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Add covering index ix_images_live for per-gallery live-image counts and auto covers

The admin gallery tree aggregates image counts and first-by-sort_order covers for every gallery.
Without this index SQLite chose ix_images_deleted_at (`deleted_at IS NULL` matches nearly all rows)
and effectively scanned the table with a temp B-tree.

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-17
"""
from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_images_live",
        "images",
        ["gallery_id", "deleted_at", "processing_status", "moderation_status", "sort_order"],
    )


def downgrade() -> None:
    op.drop_index("ix_images_live", table_name="images")
