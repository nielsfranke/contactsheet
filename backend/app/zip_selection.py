# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Short-lived memory of what a visitor picked for a ZIP download.

A browser starts a download by opening a URL, so everything it asks for has to fit in there. A
selection of a few hundred photo ids doesn't (nginx refuses URLs past 8 KB). So the client POSTs the
selection first, gets a short key back and opens ``/zip/stream?selection=<key>``.

The key grants nothing: the stream endpoint runs the same access checks as ever and resolves the
ids against the gallery again. It is derived from the content, so asking twice for the same photos
gives the same key. In-process, like the rate limiter (one uvicorn worker, see start.sh); after a
restart the client simply asks for a new one.
"""

import hashlib
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field

# As long as a gallery token: a big download that broke off can still be retried from the browser's
# download list.
TTL_S = 12 * 3600
# Bounded by the total of ids held, not by entries: one id takes ~130 bytes, so ~25 MB at most.
MAX_IDS = 200_000


@dataclass(frozen=True)
class ZipSelection:
    """What goes into one ZIP: these photos, or (``image_ids`` is None) the whole gallery together
    with the sub-galleries named by their share tokens."""

    gallery_id: str
    image_ids: frozenset[str] | None = None
    sub_tokens: frozenset[str] = frozenset()
    created: float = field(default_factory=time.monotonic, compare=False)

    @property
    def weight(self) -> int:
        return len(self.image_ids or ()) + len(self.sub_tokens) + 1

    @property
    def key(self) -> str:
        images = ["all"] if self.image_ids is None else sorted(self.image_ids)
        parts = [self.gallery_id, *images, "/", *sorted(self.sub_tokens)]
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:32]


_lock = threading.Lock()
_store: "OrderedDict[str, ZipSelection]" = OrderedDict()  # oldest first
_held = 0


def _drop(key: str) -> None:
    global _held
    entry = _store.pop(key, None)
    if entry:
        _held -= entry.weight


def remember(selection: ZipSelection) -> str:
    """Store the selection and return its key."""
    global _held
    key = selection.key
    with _lock:
        _drop(key)  # asked again → its time starts anew, at the end of the queue
        _store[key] = selection
        _held += selection.weight
        horizon = time.monotonic() - TTL_S
        while _store:
            oldest_key, oldest = next(iter(_store.items()))
            if oldest_key == key or (oldest.created > horizon and _held <= MAX_IDS):
                break
            _drop(oldest_key)
    return key


def recall(key: str, gallery_id: str) -> ZipSelection | None:
    """The selection behind a key, or None when it expired or belongs to another gallery."""
    with _lock:
        selection = _store.get(key)
    if selection is None or selection.gallery_id != gallery_id:
        return None
    if selection.created <= time.monotonic() - TTL_S:
        return None
    return selection
