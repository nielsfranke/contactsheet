# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Moves the files of deleted photos and galleries out of the public folders (see storage/trash.py).

The rows are the work list: everything with ``deleted_at`` set and ``files_trashed_at`` still empty.
A delete commits its row and calls `submit_sweep`; the files follow a moment later on a background
thread, so deleting stays instant even when the media disk has to spin up first. Whatever a sweep
misses (crash, restore in progress, a file that couldn't be moved) is picked up by the next one,
hourly at the latest (`run_periodic`).

A *full* sweep (at startup, after a restore and once a day) trusts neither the marks nor the trash.
It looks at every deleted row again, because a file can be back at its public path: the media disk
wasn't mounted when the row was ticked off, or a restored backup brought the file along. It puts
files back whose photo is live again, because the database was taken back to an older state. And
only when that worked it erases what has been in the trash for too long.
"""

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby

from sqlalchemy.orm import Session

from app import maintenance
from app.config import settings
from app.database import SessionLocal
from app.repositories import gallery_repo, image_repo
from app.services import watermark_service
from app.storage import og_cache, trash

logger = logging.getLogger(__name__)

_INTERVAL_S = 3600
# Every how many hours a full sweep is due. Not more often: it reads the media disk, which may sleep.
_FULL_EVERY = 24

# One worker: two sweeps at once would race for the same files.
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trash")
# Set while a sweep is queued but hasn't started reading the work list yet. Deleting 50 photos is
# 50 requests; one queued sweep covers them all.
_queued = threading.Event()
_full_due = threading.Event()


def submit_sweep(*, full: bool = False) -> None:
    """Queue a sweep (returns immediately). Call after committing the delete."""
    if full:
        _full_due.set()
    if _queued.is_set():
        return
    _queued.set()
    if not maintenance.submit(_executor, sweep):
        _queued.clear()


def sweep(*, full: bool = False) -> None:
    """Move everything that's deleted but still at its public path. For `full` see the module docs."""
    _queued.clear()  # before reading the list: a delete committed from here on queues a new sweep
    if _full_due.is_set():
        _full_due.clear()
        full = True
    try:
        db = SessionLocal()
        try:
            _sweep(db, recheck=full)
            if (full or settings.trash_retention_days == 0) and _recover(db):
                removed = trash.purge_expired()
                if removed:
                    logger.info("Erased %d expired trash batch(es)", removed)
        finally:
            db.close()
    except Exception:
        logger.exception("Trash sweep failed")
        if full:
            _full_due.set()  # the next sweep makes up for it


def _sweep(db: Session, *, recheck: bool) -> None:
    batch = trash.new_batch()
    failed: list[tuple[str, OSError]] = []

    # Galleries first: their whole folder moves at once, photos deleted one by one included.
    for row in gallery_repo.deleted_with_files(db, recheck=recheck):
        try:
            moved = trash.put_gallery(batch, row.id)
        except OSError as exc:
            failed.append((f"gallery {row.id}", exc))
            continue
        if moved:
            logger.info("Moved the files of deleted gallery %s to the trash", row.id)
        if row.files_trashed_at is None:
            og_cache.drop(row.id)
            gallery_repo.mark_files_trashed(db, row.id)

    photos = 0
    deleted = image_repo.deleted_with_files(db, recheck=recheck)
    for gallery_id, rows in groupby(deleted, key=lambda r: r.gallery_id):
        done = []
        for row in rows:
            try:
                if trash.put_image(batch, gallery_id, row.stored_filename):
                    photos += 1
            except OSError as exc:
                failed.append((f"photo {row.id}", exc))
                continue
            done.append(row)
        watermark_service.purge_cache(gallery_id, [row.id for row in done])
        image_repo.mark_files_trashed(db, [row.id for row in done if row.files_trashed_at is None])
    if photos:
        logger.info("Moved the files of %d deleted photo(s) to the trash", photos)
    if failed:
        what, exc = failed[0]
        logger.error(
            "Could not move all files of %d deleted item(s) to the trash, they are still reachable "
            "by their direct URL. Retrying hourly. First: %s: %s", len(failed), what, exc,
        )


def _recover(db: Session) -> bool:
    """Put files back that belong to a live photo or gallery. Deleting never leaves such files in the
    trash; taking the database back to an older state does (a restored metadata-only backup, or a
    copy of the database file put back by hand). False when that failed: then nothing may be erased."""
    try:
        if trash.is_empty():
            return True
        in_transit = trash.names_in_transit()
        photos = image_repo.live_stored_files(db)
        for name in in_transit:
            photos.pop(name, None)
        recovered = trash.recover(photos, gallery_repo.live_ids(db))
    except Exception:
        logger.exception("Could not put back all files of live photos from the trash")
        return False
    if recovered:
        logger.info("Put back %d file(s) of live photos from the trash", recovered)
    return True


def recover_live_files() -> None:
    """For a restore, which wants the files back before the first request asks for them. Never
    raises; the full sweep afterwards tries again."""
    db = SessionLocal()
    try:
        _recover(db)
    finally:
        db.close()


async def run_periodic(stop_event: asyncio.Event) -> None:
    """Hourly safety net for files a sweep couldn't move the first time; a full sweep once a day."""
    hours = 0
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=_INTERVAL_S)
        except asyncio.TimeoutError:
            hours += 1
            submit_sweep(full=hours % _FULL_EVERY == 0)
