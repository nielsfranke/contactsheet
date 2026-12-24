# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

from abc import ABC, abstractmethod
from typing import BinaryIO

# On-disk rendition tiers keyed under `{gallery_id}/{subdir}/{stored_filename}`: the source original
# plus the three previews the worker generates (see tasks/image_processing.preview_targets). Any code
# that relocates a photo's files (move/copy between galleries, the trash) must walk this full set:
# dropping one (historically `small`) orphans it in the source gallery while its URL is rebuilt from
# the new gallery id, giving a 404 preview. Single source of truth so the call sites can't drift.
IMAGE_SUBDIRS = ("original", "thumb", "small", "medium")

# Files being written into the media folders carry this suffix until they are complete and renamed.
TEMP_SUFFIX = ".tmp"


class StorageProvider(ABC):
    @abstractmethod
    def save(self, relative_path: str, data: bytes | BinaryIO) -> str:
        """Save data to relative_path. Returns the relative_path stored."""

    @abstractmethod
    def get_url(self, relative_path: str) -> str:
        """Return the public URL for a stored relative_path."""

    @abstractmethod
    def delete(self, relative_path: str) -> None:
        """Delete the file at relative_path. No-op if missing."""

    @abstractmethod
    def exists(self, relative_path: str) -> bool:
        """Return True if the file exists."""

    @abstractmethod
    def move(self, src_path: str, dst_path: str) -> bool:
        """Move a file from src_path to dst_path within the storage root. A file that went to the
        trash because its gallery was deleted is taken from there. Returns False, changing nothing,
        when there is no such file."""

    @abstractmethod
    def copy(self, src_path: str, dst_path: str) -> bool:
        """Copy a file from src_path to dst_path within the storage root; else like `move`."""

    def read_bytes(self, relative_path: str) -> bytes:
        """Read file contents as bytes."""
        raise NotImplementedError
