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
mirrors the live layout, which tells `recover` where a file belongs. Batches older than
``settings.trash_retention_days`` are erased for good. This module only knows files; which rows are
affected is `tasks/trash_task.py`'s business.
"""

import contextlib
import logging
import os
import shutil
import stat
import uuid
from collections.abc import Collection, Iterable, Iterator, Mapping
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.storage.base import IMAGE_SUBDIRS
from app.storage.files import move_file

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


def put_image(batch: str, gallery_id: str, stored_filename: str) -> bool:
    """Move a photo's files into the batch. False when none was there any more."""
    return _put_all(batch, [
        ("uploads", os.path.join(gallery_id, subdir, stored_filename)) for subdir in IMAGE_SUBDIRS
    ])


def put_gallery(batch: str, gallery_id: str) -> bool:
    """Move everything a gallery owns into the batch. False when nothing was there any more."""
    return _put_all(batch, [("uploads", gallery_id)] + [
        (area, os.path.join(parent, gallery_id)) for area, parent in _GALLERY_ASSETS
    ])


def _put_all(batch: str, items: Iterable[tuple[str, str]]) -> bool:
    """Move these (area, relative path) into the batch. What can't be moved doesn't keep the rest;
    the first error is raised at the end."""
    moved, errors = False, []
    for area, relative in items:
        try:
            moved = _put(batch, area, relative) or moved
        except OSError as exc:
            errors.append(exc)
    if errors:
        raise errors[0]
    return moved


def _put(batch: str, area: str, relative: str) -> bool:
    src = os.path.join(_area_root(area), relative)
    dst = os.path.join(batch, area, relative)
    try:
        # Not os.path.lexists: it calls a path we may not look at missing, and the file would stay.
        is_folder = stat.S_ISDIR(os.lstat(src).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if is_folder:
        _move_folder(src, dst)
    else:
        move_file(src, dst)
    return True


def _move_folder(src: str, dst: str) -> None:
    """Rename a folder. Where that's refused (branding and watermarks usually live on another volume,
    or a folder belongs to somebody else), its files are moved one by one, as far as possible."""
    try:
        os.rename(src, dst)
        return
    except OSError:
        pass
    errors: list[OSError] = []
    for dirpath, _dirs, names in os.walk(src, topdown=False, onerror=errors.append):
        target = os.path.join(dst, os.path.relpath(dirpath, src))
        for name in names:
            try:
                os.makedirs(target, exist_ok=True)
                move_file(os.path.join(dirpath, name), os.path.join(target, name))
            except FileNotFoundError:
                pass  # moved to another gallery meanwhile
            except OSError as exc:
                errors.append(exc)
        try:
            os.rmdir(dirpath)
        except OSError:
            pass  # something is left in it (see errors), or the empty shell has to stay
    if errors:
        raise errors[0]


def _batches() -> list[os.DirEntry]:
    try:
        return [e for e in os.scandir(root()) if e.is_dir(follow_symlinks=False)]
    except FileNotFoundError:
        return []


def is_empty() -> bool:
    return not _batches()


def purge_expired() -> int:
    """Erase batches past the retention for good. Returns how many were removed. The age comes from
    the folder name, not the mtime, which a backup or copy tool may have touched. Call `recover`
    first: what still belongs to a live photo must not go."""
    cutoff = datetime.now(timezone.utc).date() - timedelta(days=settings.trash_retention_days)
    removed = 0
    for entry in _batches():
        try:
            day = datetime.strptime(entry.name[:8], "%Y%m%d").date()
        except ValueError:
            continue  # not one of ours
        if day <= cutoff:
            shutil.rmtree(entry.path, ignore_errors=True)
            if os.path.lexists(entry.path):
                logger.error("Could not erase all of the expired trash batch %s", entry.path)
            else:
                removed += 1
    return removed


def locate(relative: str) -> str | None:
    """Path of a file in the trash that used to be at ``relative`` below uploads/."""
    for entry in _batches():
        candidate = os.path.join(entry.path, "uploads", relative)
        if os.path.isfile(candidate):
            return candidate
    return None


# Stored filenames on their way into another gallery, one set per running request.
_in_transit: dict[object, frozenset[str]] = {}


@contextlib.contextmanager
def in_transit(names: Iterable[str]) -> Iterator[None]:
    """Goes around moving the files of photos into another gallery *and* committing their rows. In
    between, the database still has them in the old gallery. If the new one is deleted just then,
    `recover` would take its files for lost ones and carry them back into the old gallery."""
    token = object()
    _in_transit[token] = frozenset(names)
    try:
        yield
    finally:
        del _in_transit[token]


def names_in_transit() -> set[str]:
    """What `recover` has to leave alone. Ask before reading the rows of the live photos."""
    return set().union(*list(_in_transit.values()))


def recover(photos: Mapping[str, str], galleries: Collection[str]) -> int:
    """Put back every file that belongs to a live photo or gallery, and return how many. ``photos``
    maps the stored filename of each live photo to its gallery. That name is a random UUID, so it
    says which photo a file is, wherever the photo lives today. A file still at its live path is
    never overwritten. What can't be put back doesn't keep the rest; the first error is raised at
    the end."""
    recovered, errors = 0, []
    for entry in _batches():
        for dirpath, _dirs, names in os.walk(entry.path, onerror=errors.append):
            folder = os.path.relpath(dirpath, entry.path).split(os.sep)
            for name in names:
                home = _live_path(folder, name, photos, galleries)
                if home is None or os.path.lexists(home):
                    continue
                try:
                    os.makedirs(os.path.dirname(home), exist_ok=True)
                    move_file(os.path.join(dirpath, name), home)
                except FileNotFoundError:
                    continue  # taken along into another gallery meanwhile (LocalStorage.move)
                except OSError as exc:
                    errors.append(exc)
                    continue
                recovered += 1
    if errors:
        raise errors[0]
    return recovered


def _live_path(folder: list[str], name: str, photos: Mapping[str, str], galleries: Collection[str]) -> str | None:
    """Where the file ``name`` in ``folder`` of a batch belongs, if its photo or gallery is live."""
    match folder:
        case ["uploads", _, subdir] if subdir in IMAGE_SUBDIRS and name in photos:
            return os.path.join(settings.upload_dir, photos[name], subdir, name)
        case [area, *parent, gallery_id] if (area, "/".join(parent)) in _GALLERY_ASSETS and gallery_id in galleries:
            return os.path.join(_area_root(area), *folder[1:], name)
    return None
