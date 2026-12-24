# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The trash: where the files of deleted photos and galleries wait before they are erased.

Deleting only marks a row, but nginx serves ``/uploads`` and ``/branding`` straight from disk and
never asks the backend. So the files have to leave those paths the moment something is deleted. They
are moved into a batch folder with a random name, which nginx refuses to serve::

    uploads/.trash/{YYYYMMDD}-{random}/uploads/{gallery}/{original|thumb|small|medium}/{file}
                                      /branding/{gallery-headers|gallery-covers}/{gallery}/…
                                      /watermarks/{gallery}/…

The folder sits on the media volume, so moving a photo is a rename (instant at any size). A batch
mirrors the live layout, so files can be put back by hand. Batches older than
``settings.trash_retention_days`` are erased for good. This module only knows files; which rows are
affected is `tasks/trash_task.py`'s business.
"""

import logging
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.storage.base import IMAGE_SUBDIRS

logger = logging.getLogger(__name__)

DIR_NAME = ".trash"

# Everything a gallery owns below branding/ and watermarks/ (uploads/ is one folder per gallery).
_GALLERY_ASSETS = (
    ("branding", "gallery-headers"),
    ("branding", "gallery-covers"),
    ("watermarks", ""),
)


def _area_root(area: str) -> str:
    """Live folder of a trash area. Resolved per call so tests can point the settings elsewhere."""
    return {
        "uploads": settings.upload_dir,
        "branding": settings.branding_dir,
        "watermarks": settings.watermarks_dir,
    }[area]


def root() -> str:
    return os.path.join(settings.upload_dir, DIR_NAME)


def new_batch() -> str:
    """Path of a fresh batch folder; it's created with the first file put into it."""
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    return os.path.join(root(), f"{day}-{uuid.uuid4().hex}")


def _put(batch: str, area: str, relative: str) -> None:
    """Move a live file or folder into the batch. Missing sources are fine, nothing to hide."""
    src = os.path.join(_area_root(area), relative)
    if not os.path.lexists(src):
        return
    dst = os.path.join(batch, area, relative)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    # A rename within uploads; branding and watermarks usually live on another volume (copy + delete).
    shutil.move(src, dst)


def put_image(batch: str, gallery_id: str, stored_filename: str) -> None:
    for subdir in IMAGE_SUBDIRS:
        _put(batch, "uploads", os.path.join(gallery_id, subdir, stored_filename))


def put_gallery(batch: str, gallery_id: str) -> None:
    _put(batch, "uploads", gallery_id)
    for area, parent in _GALLERY_ASSETS:
        _put(batch, area, os.path.join(parent, gallery_id))


def _batches() -> list[os.DirEntry]:
    try:
        return [e for e in os.scandir(root()) if e.is_dir(follow_symlinks=False)]
    except FileNotFoundError:
        return []


def purge_expired() -> int:
    """Erase batches past the retention for good. Returns how many were removed. The age comes from
    the folder name, not the mtime, which a backup or copy tool may have touched."""
    cutoff = datetime.now(timezone.utc).date() - timedelta(days=settings.trash_retention_days)
    removed = 0
    for entry in _batches():
        try:
            day = datetime.strptime(entry.name[:8], "%Y%m%d").date()
        except ValueError:
            continue  # not one of ours
        if day <= cutoff:
            shutil.rmtree(entry.path, ignore_errors=True)
            removed += 1
    return removed


def locate(path: str) -> str | None:
    """Where a file that used to be at the live upload path ``path`` is now, if it's in the trash.
    Lets a ZIP that was already streaming finish although a photo in it was just deleted."""
    relative = os.path.relpath(path, settings.upload_dir)
    for entry in _batches():
        candidate = os.path.join(entry.path, "uploads", relative)
        if os.path.isfile(candidate):
            return candidate
    return None


def recover(live: set[tuple[str, str]]) -> int:
    """Put files back whose photo is live (again): restoring a metadata-only backup revives rows
    that were deleted after the backup was made, while their files already sit here. ``live`` holds
    (gallery_id, stored_filename) pairs; a file still at its live path is never overwritten."""
    recovered = 0
    for entry in _batches():
        uploads = os.path.join(entry.path, "uploads")
        if not os.path.isdir(uploads):
            continue
        for gallery_id in os.listdir(uploads):
            originals = os.path.join(uploads, gallery_id, "original")
            if not os.path.isdir(originals):
                continue
            for stored_filename in os.listdir(originals):
                if (gallery_id, stored_filename) not in live:
                    continue
                for subdir in IMAGE_SUBDIRS:
                    src = os.path.join(uploads, gallery_id, subdir, stored_filename)
                    dst = os.path.join(settings.upload_dir, gallery_id, subdir, stored_filename)
                    if os.path.isfile(src) and not os.path.exists(dst):
                        os.makedirs(os.path.dirname(dst), exist_ok=True)
                        shutil.move(src, dst)
                recovered += 1
    return recovered
