# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Moves the files of deleted photos and galleries out of the public folders (see storage/trash.py).

The rows are the work list: everything with ``deleted_at`` set and ``files_trashed_at`` still empty.
A delete commits its row and calls `submit_sweep`; the files follow a moment later on a background
thread, so deleting stays instant even when the media disk has to spin up first. Whatever a sweep
misses (crash, restore in progress, a file that couldn't be moved) is picked up by the next one:
at startup and hourly (`run_periodic`).
"""

import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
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

# One worker: two sweeps at once would race for the same files.
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trash")
# Set while a sweep is queued but hasn't started reading the work list yet. Deleting 50 photos is
# 50 requests; one queued sweep covers them all.
_queued = threading.Event()
_purged_on: date | None = None


def submit_sweep() -> None:
    """Queue a sweep (returns immediately). Call after committing the delete."""
    if _queued.is_set():
        return
    _queued.set()
    if not maintenance.submit(_executor, sweep):
        _queued.clear()


def sweep() -> None:
    """Move everything that's deleted but still at its public path, then drop expired batches."""
    _queued.clear()  # before reading the list: a delete committed from here on queues a new sweep
    try:
        db = SessionLocal()
        try:
            _sweep(db)
        finally:
            db.close()
        _purge_when_due()
    except Exception:
        logger.exception("Trash sweep failed")


def _sweep(db: Session) -> None:
    batch = trash.new_batch()
    failed: list[tuple[str, OSError]] = []

    # Galleries first: their whole folder moves at once, photos deleted one by one included.
    for gallery_id in gallery_repo.ids_awaiting_trash(db):
        try:
            trash.put_gallery(batch, gallery_id)
        except OSError as exc:
            failed.append((f"gallery {gallery_id}", exc))
            continue
        og_cache.drop(gallery_id)
        gallery_repo.mark_files_trashed(db, gallery_id)
        logger.info("Moved the files of deleted gallery %s to the trash", gallery_id)

    moved = 0
    for gallery_id, rows in groupby(image_repo.awaiting_trash(db), key=lambda r: r.gallery_id):
        done = []
        for image_id, _gallery_id, stored_filename in rows:
            try:
                trash.put_image(batch, gallery_id, stored_filename)
            except OSError as exc:
                failed.append((f"photo {image_id}", exc))
                continue
            done.append(image_id)
        watermark_service.purge_cache(gallery_id, done)
        image_repo.mark_files_trashed(db, done)
        moved += len(done)
    if moved:
        logger.info("Moved the files of %d deleted photo(s) to the trash", moved)
    if failed:
        what, exc = failed[0]
        logger.error(
            "Could not move the files of %d deleted item(s) to the trash, they are still reachable "
            "by their direct URL. Retrying hourly. First: %s: %s", len(failed), what, exc,
        )


def _purge_when_due() -> None:
    """Once a day is enough, and listing the trash hourly would keep a sleeping media disk awake."""
    global _purged_on
    today = datetime.now(timezone.utc).date()
    if _purged_on == today and settings.trash_retention_days > 0:
        return
    removed = trash.purge_expired()
    _purged_on = today
    if removed:
        logger.info("Erased %d expired trash batch(es)", removed)


def recover_live_files() -> None:
    """After a restore: bring back files from the trash whose photo is live again."""
    db = SessionLocal()
    try:
        live = image_repo.live_stored_files(db)
    finally:
        db.close()
    recovered = trash.recover(live)
    if recovered:
        logger.info("Recovered the files of %d photo(s) from the trash", recovered)


async def run_periodic(stop_event: asyncio.Event) -> None:
    """Hourly safety net for files a sweep couldn't move the first time."""
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=_INTERVAL_S)
        except asyncio.TimeoutError:
            submit_sweep()
