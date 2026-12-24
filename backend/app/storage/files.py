# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Writing and moving single files so that none is ever half there, or there twice."""

import contextlib
import errno
import os
import shutil
import uuid
from collections.abc import Iterator

from app.storage.base import TEMP_SUFFIX


@contextlib.contextmanager
def complete_file(path: str) -> Iterator[str]:
    """Yield a temporary path to write to; it's renamed to ``path`` once the block is through. A full
    disk or a crash leaves no half file at ``path``, and a backup walking the folder meanwhile never
    archives one (it skips TEMP_SUFFIX files)."""
    tmp = f"{path}.{uuid.uuid4().hex}{TEMP_SUFFIX}"
    try:
        yield tmp
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def copy_file(src: str, dst: str) -> None:
    with complete_file(dst) as tmp:
        shutil.copyfile(src, tmp)
        with contextlib.suppress(OSError):  # not every network share lets us set times and modes
            shutil.copystat(src, tmp)


def move_file(src: str, dst: str) -> None:
    """Move a file by renaming it, which is instant and atomic. Between two volumes it's copied and
    then removed; when removing it fails, the copy goes again. (`shutil.move` copies whenever a
    rename is refused. In a folder the app may not write to, every attempt left one more copy.)"""
    try:
        os.rename(src, dst)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    copy_file(src, dst)
    try:
        os.remove(src)
    except OSError:
        os.remove(dst)
        raise
