# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""On-disk cache of the rendered link-preview images (og:image), one per gallery.

Lives below ``exports_dir``: on the data volume, so it answers while the media disk is asleep, never
backed up, and not reachable through a static mount. The caller checks access on every request."""

import os
import shutil
import uuid

from app.config import settings


def _gallery_dir(gallery_id: str) -> str:
    return os.path.join(settings.exports_dir, ".og-cache", gallery_id)


def read(gallery_id: str, etag: str) -> bytes | None:
    try:
        with open(os.path.join(_gallery_dir(gallery_id), f"{etag}.jpg"), "rb") as f:
            return f.read()
    except OSError:
        return None


def write(gallery_id: str, etag: str, data: bytes) -> None:
    """Store the gallery's current preview, replacing the previous one. Best effort: a full disk
    must not cost the visitor the picture."""
    target = _gallery_dir(gallery_id)
    drop(gallery_id)
    try:
        os.makedirs(target, exist_ok=True)
        tmp = os.path.join(target, f"{uuid.uuid4().hex}.tmp")
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, os.path.join(target, f"{etag}.jpg"))
    except OSError:
        pass


def drop(gallery_id: str) -> None:
    shutil.rmtree(_gallery_dir(gallery_id), ignore_errors=True)
