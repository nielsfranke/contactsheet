# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

import contextlib
import os
import shutil
from collections.abc import Callable
from typing import BinaryIO

from app.storage import trash
from app.storage.base import StorageProvider
from app.storage.files import complete_file, copy_file, move_file


class LocalStorage(StorageProvider):
    def __init__(self, base_dir: str, base_url: str = "/uploads"):
        self._base_dir = base_dir
        self._base_url = base_url.rstrip("/")

    def _full_path(self, relative_path: str) -> str:
        full = os.path.realpath(os.path.join(self._base_dir, relative_path))
        base = os.path.realpath(self._base_dir)
        if not full.startswith(base + os.sep) and full != base:
            raise ValueError("Path escapes storage root")
        return full

    def save(self, relative_path: str, data: bytes | BinaryIO) -> str:
        full = self._full_path(relative_path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with complete_file(full) as tmp, open(tmp, "wb") as f:
            if isinstance(data, bytes):
                f.write(data)
            else:
                shutil.copyfileobj(data, f, 1024 * 1024)
        return relative_path

    def get_url(self, relative_path: str) -> str:
        safe = os.path.normpath(relative_path).lstrip("/")
        return f"{self._base_url}/{safe}"

    def delete(self, relative_path: str) -> None:
        full = self._full_path(relative_path)
        try:
            os.remove(full)
        except FileNotFoundError:
            pass

    def exists(self, relative_path: str) -> bool:
        return os.path.isfile(self._full_path(relative_path))

    def move(self, src_path: str, dst_path: str) -> bool:
        return self._transfer(move_file, src_path, dst_path)

    def copy(self, src_path: str, dst_path: str) -> bool:
        return self._transfer(copy_file, src_path, dst_path)

    def _transfer(self, transfer: Callable[[str, str], None], src_path: str, dst_path: str) -> bool:
        src = self._full_path(src_path)
        dst = self._full_path(dst_path)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        # First its own place, then the trash. Deleted files go in that direction, so one that has
        # just left the first is in the second by now.
        for find in (lambda: src, lambda: trash.locate(src_path)):
            found = find()
            if found is not None:
                with contextlib.suppress(FileNotFoundError):
                    transfer(found, dst)
                    return True
        return False

    def read_bytes(self, relative_path: str) -> bytes:
        with open(self._full_path(relative_path), "rb") as f:
            return f.read()
