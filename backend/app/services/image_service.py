# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import logging
import os
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.config import settings
from app.errors import CodedHTTPException
from app.models.gallery import Gallery
from app.models.image import Image
from app.realtime import publish as realtime_publish, publish_admin as realtime_publish_admin
from app.repositories import activity_repo, collection_repo, comment_repo, gallery_repo, image_repo, like_repo, vote_repo
from app.schemas.image import GlobalSearchResult, ImageResponse, ImageUpdate, PhotoPage, UploadResponse
from app.services import gallery_service, notification_service, watermark_service
from app.storage import format_detect, trash
from app.storage.base import IMAGE_SUBDIRS, StorageProvider
from app.tasks import trash_task
from app.tasks.image_processing import resize_bytes, submit_image_processing

logger = logging.getLogger(__name__)

# Number of leading bytes sniffed to detect the file format (covers every magic in format_detect).
_HEADER_BYTES = 32

# Human-readable list of accepted formats, for the "unsupported type" error.
_ACCEPTED_LABEL = "JPEG, PNG, WebP, TIFF, PSD, camera RAW, MP4, MOV, WebM"

# Max files a public visitor may send in one client-upload request.
CLIENT_UPLOAD_MAX_FILES = 50

# Formats a public visitor may upload (format_detect keys): the browser-native trio. Working
# documents and camera RAW stay admin-only — their decoders are the attack surface, not the need.
CLIENT_UPLOAD_FORMATS = frozenset({"jpeg", "png", "webp"})
# A gallery with `client_upload_large_files` on (photographer opt-in, per gallery) additionally
# accepts working documents — e.g. a client delivering retouched PSB masters. RAW stays admin-only.
CLIENT_UPLOAD_LARGE_FORMATS = CLIENT_UPLOAD_FORMATS | {"psd", "psb", "tiff"}

# Large working-document formats that get the multi-GB `max_document_bytes` ceiling (admin uploads
# only) rather than the regular image cap. Keyed on the detected format's `key`.
_LARGE_DOCUMENT_KEYS = {"psd", "psb", "tiff"}


def _ensure_free_space(needed: int) -> None:
    """507 unless both the upload spool and the media volume have `needed` bytes free. Client
    uploads pass a reserve: an anonymous uploader must never fill the disk the database lives on."""
    for path in (settings.exports_dir, settings.upload_dir):
        if shutil.disk_usage(path).free < needed:
            raise CodedHTTPException(
                status_code=status.HTTP_507_INSUFFICIENT_STORAGE,
                code="storage_full",
                detail="Not enough storage space for this upload",
            )


def _unsupported_type(allowed_keys: frozenset[str] | None) -> CodedHTTPException:
    """415 for a file outside the accepted set. Client uploads (`allowed_keys` set) get their own
    code so the visitor isn't told to try TIFF/PSD/RAW the gallery won't take."""
    if allowed_keys is None:
        return CodedHTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            code="upload_unsupported_type",
            detail=f"Unsupported file type. Allowed: {_ACCEPTED_LABEL}",
        )
    label = ", ".join(sorted(k.upper() for k in allowed_keys))
    return CodedHTTPException(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        code="client_upload_unsupported_type",
        detail=f"Unsupported file type. Allowed: {label}",
    )


def _image_to_response(
    image: Image,
    storage: StorageProvider,
    include_original_url: bool = False,
    comment_count: int = 0,
    annotation_count: int = 0,
    watermarked: bool = False,
    share_token: str | None = None,
    proxy_variants: bool = False,
    include_exif: bool = True,
    include_iptc: bool = True,
    capture_rank: int | None = None,
) -> ImageResponse:
    gallery_id = image.gallery_id
    sf = image.stored_filename

    # Route media through the access-checked Python proxy whenever the gallery is protected (see
    # gallery_service.variants_protected: watermark, downloads off, password, expiry). The proxy
    # serves by image.id and never exposes the stored_filename, so a viewer can't derive the sibling
    # static `…/original/{sf}` path, and it re-checks the gallery JWT on every fetch. Public-only
    # (needs share_token); admin keeps the direct static URLs.
    proxied = proxy_variants and share_token

    def url(variant: str) -> str:
        if proxied:
            return gallery_service.proxy_media_url(share_token, image.id, sf, variant)
        return storage.get_url(f"{gallery_id}/{variant}/{sf}")

    thumb_url = None
    small_url = None
    medium_url = None
    video_url = None
    if image.is_video:
        # No renditions; the original streams directly to a <video> tag. Always
        # exposed so clips play even when the download button is hidden, and even
        # in watermark-protected galleries (video can't be watermarked).
        video_url = url("original")
    elif image.processing_status == "done":
        thumb_url = url("thumb")
        small_url = url("small")
        medium_url = url("medium")

    original_url = None
    if include_original_url and (image.is_video or not watermarked):
        original_url = url("original")

    # Metadata is gated server-side, not just hidden by the UI: EXIF carries GPS coordinates and
    # IPTC free text — a gallery with `show_exif` off must not hand them to anyone with the link.
    exif = None
    if include_exif and image.exif_data:
        try:
            exif = json.loads(image.exif_data)
        except Exception:
            pass

    iptc = None
    if include_iptc and image.iptc_data:
        try:
            iptc = json.loads(image.iptc_data)
        except Exception:
            pass

    return ImageResponse.model_validate({
        **image.__dict__,
        "exif_data": exif,
        "iptc_data": iptc,
        "thumb_url": thumb_url,
        "small_url": small_url,
        "medium_url": medium_url,
        "original_url": original_url,
        "video_url": video_url,
        "comment_count": comment_count,
        "annotation_count": annotation_count,
        "capture_rank": capture_rank,
    })


def _capture_ranks(images: list[Image]) -> dict[str, int]:
    """Rank each image by its EXIF capture timestamp (`DateTimeOriginal`, fixed-width so the raw
    string orders chronologically); equal timestamps share a rank, undated images are absent.

    Lets the "Capture Date" sort work on the public surface even when `show_exif` is off: the rank
    reveals only the order — which the sorted grid shows anyway — not the time, camera or GPS."""
    keys: dict[str, str] = {}
    for img in images:
        if not img.exif_data:
            continue
        try:
            v = json.loads(img.exif_data).get("DateTimeOriginal")
        except Exception:
            continue
        if isinstance(v, str) and v.strip():
            keys[img.id] = v
    order = {k: i for i, k in enumerate(sorted(set(keys.values())))}
    return {iid: order[k] for iid, k in keys.items()}


def _public_serializer_kwargs(gallery: Gallery, watermark_enabled: bool) -> dict:
    """The one place the public-surface serialization rules live. Every public endpoint that returns
    an `ImageResponse` (listing, flag/rate/like echoes) goes through this so the gates can't drift:
    originals only with downloads on, media via the proxy for protected galleries, metadata only when
    the photographer turned it on."""
    return {
        "include_original_url": gallery.downloads_enabled,
        "watermarked": watermark_enabled,
        "share_token": gallery.share_token,
        "proxy_variants": gallery_service.variants_protected(gallery),
        "include_exif": gallery.show_exif,
        "include_iptc": gallery.show_iptc,
    }


def public_image_response(
    db: Session, gallery: Gallery, image: Image, storage: StorageProvider, watermark_enabled: bool
) -> ImageResponse:
    """Serialize one image for a public (client-facing) response."""
    count = comment_repo.count_for_image(db, image.id)
    acount = comment_repo.anchored_counts_for_images(db, [image.id]).get(image.id, 0)
    return _image_to_response(
        image, storage, comment_count=count, annotation_count=acount,
        **_public_serializer_kwargs(gallery, watermark_enabled),
    )


def list_public_images(
    db: Session, gallery: Gallery, storage: StorageProvider, watermark_enabled: bool
) -> list[ImageResponse]:
    """The public listing: approved images only, serialized with the public gates."""
    return list_images(
        db, gallery.id, storage, only_approved=True,
        **_public_serializer_kwargs(gallery, watermark_enabled),
    )


def list_images(
    db: Session,
    gallery_id: str,
    storage: StorageProvider,
    include_original_url: bool = False,
    watermarked: bool = False,
    share_token: str | None = None,
    only_approved: bool = False,
    proxy_variants: bool = False,
    include_exif: bool = True,
    include_iptc: bool = True,
) -> list[ImageResponse]:
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    images = image_repo.get_by_gallery(db, gallery_id, only_approved=only_approved)
    image_ids = [img.id for img in images]
    counts = comment_repo.counts_for_images(db, image_ids)
    anno_counts = comment_repo.anchored_counts_for_images(db, image_ids)
    ranks = _capture_ranks(images)
    return [
        _image_to_response(
            img, storage, include_original_url, counts.get(img.id, 0),
            anno_counts.get(img.id, 0), watermarked, share_token,
            proxy_variants=proxy_variants, include_exif=include_exif, include_iptc=include_iptc,
            capture_rank=ranks.get(img.id),
        )
        for img in images
    ]


def search_images(
    db: Session,
    ranked: list[tuple[str, float]],
    storage: StorageProvider,
) -> list[ImageResponse]:
    """Serialize semantic-search hits (admin view), preserving the similarity ranking. `ranked` is
    a list of (image_id, score) pairs; missing/soft-deleted ids are dropped."""
    if not ranked:
        return []
    image_ids = [iid for iid, _ in ranked]
    images = image_repo.get_many(db, image_ids)
    counts = comment_repo.counts_for_images(db, image_ids)
    anno_counts = comment_repo.anchored_counts_for_images(db, image_ids)
    out: list[ImageResponse] = []
    for iid, _score in ranked:
        img = images.get(iid)
        if img is None:
            continue
        out.append(
            _image_to_response(
                img, storage, True, counts.get(iid, 0), anno_counts.get(iid, 0)
            )
        )
    return out


def _with_gallery_context(
    db: Session, responses: list[ImageResponse]
) -> list[GlobalSearchResult]:
    """Tag each serialized image with its gallery's name + share token (for the overview's badge +
    deep-link). One batched gallery fetch, order preserved."""
    galleries = gallery_repo.get_by_ids(db, [r.gallery_id for r in responses])
    out: list[GlobalSearchResult] = []
    for r in responses:
        g = galleries.get(r.gallery_id)
        out.append(
            GlobalSearchResult(
                **r.model_dump(),
                gallery_name=g.name if g else "",
                gallery_share_token=g.share_token if g else "",
            )
        )
    return out


def global_search_images(
    db: Session,
    ranked: list[tuple[str, float]],
    storage: StorageProvider,
) -> list[GlobalSearchResult]:
    """Instance-wide semantic search hits, each tagged with its gallery context."""
    return _with_gallery_context(db, search_images(db, ranked, storage))


def list_all_photos(
    db: Session,
    storage: StorageProvider,
    sort: str,
    direction: str,
    limit: int,
    offset: int,
    name_filter: str | None = None,
) -> PhotoPage:
    """A page of the cross-gallery "All Photos" browser — every photo, sorted by date/name, each
    tagged with its gallery. `name_filter` narrows by filename (the fallback search when semantic
    search is off); semantic search uses a separate path."""
    items, total = image_repo.list_all(db, sort, direction, limit, offset, name_filter=name_filter)
    ids = [img.id for img in items]
    counts = comment_repo.counts_for_images(db, ids)
    anno_counts = comment_repo.anchored_counts_for_images(db, ids)
    responses = [
        _image_to_response(img, storage, True, counts.get(img.id, 0), anno_counts.get(img.id, 0))
        for img in items
    ]
    return PhotoPage(
        items=_with_gallery_context(db, responses), total=total, offset=offset, limit=limit
    )


def _basename(name: str | None) -> str:
    """Strip any folder path a folder-upload sends as the filename (POSIX or Windows separators)."""
    return (name or "").replace("\\", "/").rsplit("/", 1)[-1]


def check_duplicates(db: Session, gallery_id: str, filenames: list[str]) -> dict[str, int]:
    """Pre-flight for the upload dialog: which of these filenames already exist (live) in the gallery,
    and how many copies each. Compares on basenames (matching how uploads store `original_filename`)."""
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    names = [_basename(f) for f in filenames]
    return image_repo.filename_counts(db, gallery_id, names)


def _next_versioned_name(existing: set[str], filename: str) -> str:
    """Lowest free `stem_vN.ext` (N ≥ 2) not already among the gallery's live filenames — the
    'keep both' rename the photographer asked for (`_v2`, `_v3`, …)."""
    stem, ext = os.path.splitext(filename)
    n = 2
    while f"{stem}_v{n}{ext}" in existing:
        n += 1
    return f"{stem}_v{n}{ext}"


def _replace_in_place(
    db: Session,
    matches: list[Image],
    gallery_id: str,
    new_stored: str,
    *,
    file_size: int,
    mime: str,
    is_video: bool,
    storage: StorageProvider,
) -> Image:
    """Overwrite the newest same-name photo with freshly-uploaded bytes, keeping its id (so comments,
    votes, ratings, likes, collection membership, sort order and any gallery cover pointing at it all
    survive) and soft-deleting older same-name siblings so exactly one live row keeps the name. The
    new original bytes are already saved under `new_stored`; the target's stale renditions are dropped
    and reprocessing is enqueued."""
    target = matches[0]  # newest (live_by_filename is created_at DESC)
    old_stored = target.stored_filename
    for sibling in matches[1:]:
        image_repo.soft_delete(db, sibling)
    if matches[1:]:
        trash_task.submit_sweep()
    # Row first, files second: if the commit fails the live row still points at files that exist.
    updated = image_repo.update_fields(
        db,
        target,
        stored_filename=new_stored,
        file_size=file_size,
        mime_type=mime,
        is_video=is_video,
        width=None,
        height=None,
        exif_data=None,
        iptc_data=None,
        processing_status="done" if is_video else "pending",
        processing_attempts=0,
        embedding_status="skipped" if is_video else "pending",
    )
    for subdir in IMAGE_SUBDIRS:
        storage.delete(f"{gallery_id}/{subdir}/{old_stored}")
    # Never served again (cache names and URLs carry the file version), just dead weight.
    watermark_service.purge_cache(gallery_id, [target.id])
    if not is_video:
        submit_image_processing(updated.id, gallery_id, new_stored)
    realtime_publish(gallery_id, "image", image_id=updated.id)
    return updated


def _original_missing() -> CodedHTTPException:
    return CodedHTTPException(
        status_code=status.HTTP_409_CONFLICT,
        code="original_missing",
        detail="The file of a photo is missing on the server; the photo stays where it is",
    )


def require_originals(images: list[Image], storage: StorageProvider) -> None:
    """Refuse to move or copy a set of photos if one has no original (media disk not mounted, file
    lost), before anything has been changed."""
    for image in images:
        path = f"{image.gallery_id}/original/{image.stored_filename}"
        if not storage.exists(path) and trash.locate(path) is None:
            raise _original_missing()


def _carry_files(
    transfer: Callable[[str, str], bool], image: Image, target_gallery_id: str, stored_filename: str
) -> None:
    """Take a photo's files along into another gallery; `transfer` is the storage's `move` or `copy`.

    Without its original the photo is refused: a row pointing to a place that never got the file is a
    lost photo. The previews may be missing (still being rendered, a video), and one that can't be
    carried is rendered again at the next start."""
    def carry(subdir: str) -> bool:
        return transfer(
            f"{image.gallery_id}/{subdir}/{image.stored_filename}",
            f"{target_gallery_id}/{subdir}/{stored_filename}",
        )

    if not carry("original"):
        raise _original_missing()
    for subdir in IMAGE_SUBDIRS:
        if subdir != "original":
            try:
                carry(subdir)
            except OSError as exc:
                logger.warning("Photo %s lost its %s preview on the way: %s", image.id, subdir, exc)


def _sweep_if_deleted(db: Session, gallery_id: str) -> None:
    """Call after files have arrived in a gallery. If it was deleted meanwhile, it may be ticked off
    already, and what came later would stay public until the next full sweep."""
    if gallery_repo.get_by_id(db, gallery_id) is None:
        trash_task.submit_sweep(full=True)


def _detach_from_source_gallery(db: Session, source_gallery_id: str, image_ids: list[str]) -> None:
    """Bookkeeping when images leave a gallery: the source's pinned cover (if it was one of them)
    falls back to auto, their membership in the source's collections is dropped, and the source's
    watermark cache for them is purged. Caller commits."""
    source = gallery_repo.get_by_id(db, source_gallery_id)
    if source and source.cover_image_id in image_ids:
        source.cover_image_id = None
    collection_repo.remove_images_from_gallery(db, source_gallery_id, image_ids)
    watermark_service.purge_cache(source_gallery_id, image_ids)


@dataclass(frozen=True)
class _IncomingFile:
    """One file of an upload request that passed every check and can be stored."""

    file: UploadFile
    fmt: format_detect.Format
    size: int
    original_filename: str
    action: str | None  # duplicate resolution: "replace" | "keep_both" | None


def _byte_size(file: UploadFile) -> int:
    if file.size is not None:
        return file.size
    file.file.seek(0, os.SEEK_END)
    size = file.file.tell()
    file.file.seek(0)
    return size


def _check_incoming(
    file: UploadFile,
    name: str,
    action: str | None,
    *,
    max_image_bytes: int | None,
    allow_video: bool,
    allowed_keys: frozenset[str] | None,
) -> _IncomingFile:
    """Format and size check of one file; raises the coded error it has earned."""
    # Detect the real format from the leading bytes — the browser content_type is unreliable
    # (often empty/octet-stream) for TIFF/PSD/RAW. Peek the header, then rewind for the copy. The
    # format comes from the bytes themselves, so a spoofed extension can't smuggle a different type.
    header = file.file.read(_HEADER_BYTES)
    file.file.seek(0)
    fmt = format_detect.detect_format(header, file.filename or "")
    if fmt is None:
        raise _unsupported_type(allowed_keys)
    if fmt.kind == "video" and not allow_video:
        raise CodedHTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            code="client_upload_video",
            detail="Video upload is not available for client uploads — images only",
        )
    if allowed_keys is not None and fmt.key not in allowed_keys:
        # The public path never reaches the PSD/TIFF/RAW decoders (Pillow plugins + LibRaw):
        # they're the historically fuzz-rich ones and an anonymous visitor doesn't need them.
        # (Exception: PSD/PSB/TIFF in a gallery the photographer opted into large files.)
        raise _unsupported_type(allowed_keys)

    # Per-format size ceiling: videos are stored as-is (large cap); large working documents
    # (PSD/PSB/TIFF) get the multi-GB document cap on the admin path (and client uploads to a
    # large-files gallery) — other client uploads keep their own small per-file cap
    # (max_image_bytes is set → not None). Everything else = 300 MB.
    if fmt.kind == "video":
        size_cap = settings.max_video_bytes
    elif max_image_bytes is None and fmt.key in _LARGE_DOCUMENT_KEYS:
        size_cap = settings.max_document_bytes
    else:
        size_cap = max_image_bytes or settings.max_upload_bytes
    size = _byte_size(file)
    if size > size_cap:
        raise _too_large()
    return _IncomingFile(file=file, fmt=fmt, size=size, original_filename=name, action=action)


def _too_large() -> CodedHTTPException:
    return CodedHTTPException(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
        code="upload_too_large",
        detail="File exceeds maximum upload size",
    )


def _refused(rejected: list[tuple[int, str, CodedHTTPException]]) -> CodedHTTPException:
    """One error for a request with unusable files. It names them all (`rejected`, by position in
    the request), so a client can drop exactly those and send the rest again."""
    _index, name, first = rejected[0]
    more = f" (and {len(rejected) - 1} more refused)" if len(rejected) > 1 else ""
    return CodedHTTPException(
        status_code=first.status_code,
        code=first.code,
        detail=f"{name}: {first.detail}{more}",
        extra={"rejected": [
            {"index": index, "file": file_name, "code": exc.code} for index, file_name, exc in rejected
        ]},
    )


def upload_images(
    db: Session,
    gallery_id: str,
    files: list[UploadFile],
    storage: StorageProvider,
    uploaded_by: str | None = None,
    moderation_status: str = "approved",
    max_image_bytes: int | None = None,
    max_total_bytes: int | None = None,
    allow_video: bool = True,
    allowed_keys: frozenset[str] | None = None,
    duplicate_actions: dict[str, str] | None = None,
    min_free_bytes: int | None = None,
) -> list[UploadResponse]:
    """Store the files of one request, all or nothing: every file is checked before the first one is
    saved. Otherwise a single bad file would fail the request with the files before it already in the
    gallery, and sending the batch again would duplicate them.

    `duplicate_actions` maps an incoming `original_filename` → "replace" | "keep_both" | "skip".
    A name absent from the map keeps the legacy behaviour (silent append) — the backward-compat
    contract for PAT clients (Lightroom/Capture One) that never send it. See
    docs/architecture/duplicate-filename-upload-resolution.md."""
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")

    actions = duplicate_actions or {}
    incoming: list[_IncomingFile] = []
    rejected: list[tuple[int, str, CodedHTTPException]] = []
    for index, file in enumerate(files):
        # Folder uploads send a relative path as the filename (e.g. "shoot/IMG_1.jpg").
        # Keep only the base name so exports, ZIPs and copy-filenames never leak the path.
        # Handle both POSIX and Windows separators regardless of host OS.
        name = _basename(file.filename)
        action = actions.get(name)
        if action == "skip":
            continue
        try:
            incoming.append(_check_incoming(
                file, name, action,
                max_image_bytes=max_image_bytes, allow_video=allow_video, allowed_keys=allowed_keys,
            ))
        except CodedHTTPException as exc:
            rejected.append((index, name, exc))
    if rejected:
        raise _refused(rejected)

    total_bytes = sum(item.size for item in incoming)
    # Client uploads: a per-request total, so one request can't bring unbounded bytes, and a free
    # space reserve the request has to leave behind.
    if max_total_bytes and total_bytes > max_total_bytes:
        raise _too_large()
    if min_free_bytes is not None:
        _ensure_free_space(min_free_bytes + total_bytes)

    # Live filenames, loaded once, so "keep both" can pick the next free `_vN` — and a second same-name
    # file *within this batch* bumps to `_v3` (we add each assigned name back into the set).
    live_names = image_repo.live_filenames(db, gallery_id) if actions else set()
    stored = [
        _store_incoming(
            db, gallery_id, item, live_names, storage,
            uploaded_by=uploaded_by, moderation_status=moderation_status,
        )
        for item in incoming
    ]
    _sweep_if_deleted(db, gallery_id)
    return stored


def _store_incoming(
    db: Session,
    gallery_id: str,
    item: _IncomingFile,
    live_names: set[str],
    storage: StorageProvider,
    *,
    uploaded_by: str | None,
    moderation_status: str,
) -> UploadResponse:
    """Save one checked file and its row, then queue its renditions."""
    is_video = item.fmt.kind == "video"
    stored_filename = f"{uuid.uuid4()}{item.fmt.ext}"
    original_filename = item.original_filename or stored_filename

    # Starlette already spooled the body on the data volume (see spool_dir); this is the one copy
    # to its final place on the media volume.
    storage.save(f"{gallery_id}/original/{stored_filename}", item.file.file)

    # Duplicate resolution (keyed by the true basename, before any rename):
    #   keep_both → rename the incoming file to the next free `_vN` (stored name is already unique)
    #   replace   → overwrite the newest same-name photo in place
    # A name not in the map keeps the legacy silent-append behaviour.
    if item.action == "keep_both":
        original_filename = _next_versioned_name(live_names, original_filename)
        live_names.add(original_filename)
    image = None
    if item.action == "replace":
        matches = image_repo.live_by_filename(db, gallery_id, original_filename)
        # No live match (raced with a delete since the pre-flight) → fall through to a normal add.
        if matches:
            image = _replace_in_place(
                db, matches, gallery_id, stored_filename,
                file_size=item.size, mime=item.fmt.mime, is_video=is_video, storage=storage,
            )

    if image is None:
        # Videos need no Pillow pipeline — the browser renders its own poster, so the
        # row is "done" on arrival. Images stay "pending" until thumb/medium exist.
        image = image_repo.create(
            db,
            id=str(uuid.uuid4()),
            gallery_id=gallery_id,
            original_filename=original_filename,
            stored_filename=stored_filename,
            file_size=item.size,
            mime_type=item.fmt.mime,
            sort_order=image_repo.append_position(gallery_id),
            processing_status="done" if is_video else "pending",
            # Videos are never embedded; mark them skipped up front so the index status is accurate
            # without waiting for a backfill pass. Images are indexed after their renditions exist.
            embedding_status="skipped" if is_video else "pending",
            is_video=is_video,
            uploaded_by=uploaded_by,
            moderation_status=moderation_status,
            created_at=datetime.now(timezone.utc),
        )
        if not is_video:
            submit_image_processing(image.id, gallery_id, stored_filename)

    return UploadResponse(
        id=image.id,
        original_filename=image.original_filename,
        file_size=image.file_size,
        mime_type=image.mime_type,
        processing_status=image.processing_status,
        is_video=is_video,
    )


def client_upload_images(
    db: Session,
    gallery: Gallery,
    files: list[UploadFile],
    uploader: str | None,
    storage: StorageProvider,
    ip: str | None = None,
) -> list[UploadResponse]:
    """Public client upload. Gated by the gallery's client_upload_enabled toggle; the caller is
    responsible for the password access check. Files become visible like any other photo."""
    if not gallery.client_upload_enabled:
        raise CodedHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            code="client_upload_disabled",
            detail="Client upload is not enabled for this gallery",
        )
    if not files:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No files provided")
    if len(files) > CLIENT_UPLOAD_MAX_FILES:
        raise CodedHTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="client_upload_too_many",
            detail=f"Too many files in one upload (max {CLIENT_UPLOAD_MAX_FILES})",
        )
    name = (uploader or "").strip()[:100] or "Guest"
    # Moderated galleries hold client uploads in the approval queue until the photographer reviews;
    # otherwise they're public the moment processing finishes (legacy behaviour).
    pending = bool(gallery.client_upload_moderation)
    # Large-files opt-in: the admin tier's caps (300 MB images / multi-GB PSD/PSB/TIFF, no
    # per-request total). Otherwise the strict guest caps bound attacker-controlled disk use.
    large = bool(gallery.client_upload_large_files)
    results = upload_images(
        db, gallery.id, files, storage,
        uploaded_by=name,
        moderation_status="pending" if pending else "approved",
        max_image_bytes=None if large else settings.client_upload_max_file_bytes,
        max_total_bytes=None if large else settings.client_upload_max_total_bytes,
        allow_video=False,
        allowed_keys=CLIENT_UPLOAD_LARGE_FORMATS if large else CLIENT_UPLOAD_FORMATS,
        min_free_bytes=settings.client_upload_min_free_bytes,
    )
    if results:
        # Record the client contribution in the activity log (admin uploads go a different path
        # and are never logged here). IP is attached only when IP logging is enabled.
        activity_repo.log(
            db, gallery.id, "uploaded", name, ip=ip, meta={"count": len(results)}
        )
    if pending and results:
        notification_service.enqueue(
            db, gallery.id, "upload", name, meta={"count": len(results)}
        )
    return results


def update_image(db: Session, image_id: str, data: ImageUpdate) -> Image:
    image = image_repo.get_by_id(db, image_id)
    if not image:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")

    updates: dict = {}
    if data.sort_order is not None:
        updates["sort_order"] = data.sort_order
    if data.color_flag is not None:
        updates["color_flag"] = data.color_flag
    if data.rating is not None:
        updates["rating"] = data.rating
    if data.original_filename is not None:
        updates["original_filename"] = data.original_filename.strip() or image.original_filename

    if updates:
        image = image_repo.update_fields(db, image, **updates)
        realtime_publish(image.gallery_id, "image", image_id=image_id)
    return image


def move_image(db: Session, image_id: str, target_gallery_id: str, storage: StorageProvider) -> Image:
    image = image_repo.get_by_id(db, image_id)
    if not image:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")
    target = gallery_repo.get_by_id(db, target_gallery_id)
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target gallery not found")
    if image.gallery_id == target_gallery_id:
        return image

    src_gallery = image.gallery_id
    with trash.in_transit([image.stored_filename]):
        _carry_files(storage.move, image, target_gallery_id, image.stored_filename)
        _detach_from_source_gallery(db, src_gallery, [image_id])
        moved = image_repo.update_fields(
            db, image, gallery_id=target_gallery_id, sort_order=image_repo.append_position(target_gallery_id)
        )
    _sweep_if_deleted(db, target_gallery_id)
    # Per-reviewer likes/votes are filtered by gallery_id, so they must follow the image to its new
    # gallery — otherwise the heart reads empty there while a stale like silently lingers.
    like_repo.reassign_gallery(db, image_id, target_gallery_id)
    vote_repo.reassign_gallery(db, image_id, target_gallery_id)
    realtime_publish(src_gallery, "image", image_id=image_id)
    realtime_publish(target_gallery_id, "image", image_id=image_id)
    return moved


def copy_image_to_gallery(
    db: Session, image: Image, target_gallery_id: str, storage: StorageProvider
) -> Image:
    """Duplicate an image (a new row + new files) to the end of another gallery. Intrinsic metadata
    carries over; feedback (flag/likes/uploader/moderation) is reset so the copy starts clean —
    comments, annotations and votes are keyed by image id, so the new row simply has none."""
    ext = os.path.splitext(image.stored_filename)[1]
    new_filename = f"{uuid.uuid4()}{ext}"
    _carry_files(storage.copy, image, target_gallery_id, new_filename)

    # The copy inherits the source's real state (done / no_preview / error). A source still being
    # rendered has no (or partial) renditions to copy, and its worker only writes the *source's*
    # files — so the copy is queued for its own rendering instead of being marked "done" (→ 404s).
    still_rendering = image.processing_status == "pending" and not image.is_video
    copy = image_repo.create(
        db,
        gallery_id=target_gallery_id,
        original_filename=image.original_filename,
        stored_filename=new_filename,
        width=image.width,
        height=image.height,
        file_size=image.file_size,
        mime_type=image.mime_type,
        exif_data=image.exif_data,
        iptc_data=image.iptc_data,
        tags=image.tags,
        is_video=image.is_video,
        video_poster_filename=image.video_poster_filename,
        processing_status="pending" if still_rendering else image.processing_status,
        sort_order=image_repo.append_position(target_gallery_id),
        # feedback intentionally reset (defaults): color_flag="none", likes=0,
        # uploaded_by=None, moderation_status="approved".
    )
    if still_rendering:
        submit_image_processing(copy.id, target_gallery_id, new_filename)
    return copy


def transfer_images(
    db: Session,
    *,
    image_ids: list[str],
    source_gallery_id: str,
    target_gallery_id: str,
    operation: str,
    storage: StorageProvider,
) -> list[Image]:
    """Copy or move a set of images from one gallery to another, appended in the given order. The
    single bulk primitive behind both 'create gallery from images' and 'copy/move to an existing
    gallery'."""
    if source_gallery_id == target_gallery_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Source and target are the same gallery")
    if not gallery_repo.get_by_id(db, target_gallery_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target gallery not found")

    live = {img.id: img for img in image_repo.get_by_gallery(db, source_gallery_id)}
    # Keep only ids belonging to the source (preserve order, drop dupes), like collection create.
    seen: set[str] = set()
    ordered = [live[i] for i in image_ids if i in live and not (i in seen or seen.add(i))]
    if not ordered:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No valid images to transfer")
    require_originals(ordered, storage)

    if operation == "copy":
        copies = [copy_image_to_gallery(db, image, target_gallery_id, storage) for image in ordered]
        _sweep_if_deleted(db, target_gallery_id)
        realtime_publish(target_gallery_id, "image")
        return copies

    # Move: batch the row updates + like/vote reassignments and publish once per gallery —
    # per-image move_image() would re-count the target, commit three times and publish twice
    # for every image (O(n·m) on large transfers).
    base = image_repo.next_position(db, target_gallery_id)
    moved: list[Image] = []
    with trash.in_transit([img.stored_filename for img in ordered]):
        try:
            for image in ordered:
                _carry_files(storage.move, image, target_gallery_id, image.stored_filename)
                image.gallery_id = target_gallery_id
                image.sort_order = base + len(moved)
                moved.append(image)
        finally:
            # Even if it broke off half-way (disk error): the rows follow the files already moved.
            _finish_bulk_move(db, moved, source_gallery_id, target_gallery_id)
    return moved


def _finish_bulk_move(db: Session, moved: list[Image], source_gallery_id: str, target_gallery_id: str) -> None:
    moved_ids = [img.id for img in moved]
    _detach_from_source_gallery(db, source_gallery_id, moved_ids)
    db.commit()
    # Per-reviewer likes/votes are filtered by gallery_id, so they must follow the images (see
    # move_image).
    like_repo.reassign_gallery_bulk(db, moved_ids, target_gallery_id)
    vote_repo.reassign_gallery_bulk(db, moved_ids, target_gallery_id)
    _sweep_if_deleted(db, target_gallery_id)
    realtime_publish(source_gallery_id, "image")
    realtime_publish(target_gallery_id, "image")


def use_image_as_header(
    db: Session, gallery_id: str, image_id: str, storage: StorageProvider, header_dir: str
) -> None:
    import uuid as _uuid
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    image = image_repo.get_by_id(db, image_id)
    if not image or image.gallery_id != gallery_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")
    if image.is_video:
        # A video has no Pillow-readable rendition; resize_bytes below would fail on it. Reject
        # cleanly instead of writing a broken header.
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot use a video as the header image")
    if image.processing_status != "done":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Image not yet processed")

    src_path = f"{gallery_id}/medium/{image.stored_filename}"
    if not storage.exists(src_path):
        # Renditions not ready (or none for this format) → fall back to the original. Bound it below
        # so a missing `medium` can't make the header a multi-MB original (which broke WhatsApp link
        # previews). See docs/architecture/header-cover-uploads-and-og-image-sizing.md.
        src_path = f"{gallery_id}/original/{image.stored_filename}"

    # Header is stored as a bounded JPEG regardless of source.
    filename = f"{_uuid.uuid4()}.jpg"
    dst_dir = os.path.join(header_dir, gallery_id)
    os.makedirs(dst_dir, exist_ok=True)

    # Generate and write the new header *before* touching the old one — if resize_bytes raises
    # (corrupt rendition), the gallery must keep its working header instead of pointing at a
    # deleted file.
    data = resize_bytes(
        storage.read_bytes(src_path), settings.header_max_px, settings.header_quality
    )
    with open(os.path.join(dst_dir, filename), "wb") as f:
        f.write(data)

    old_filename = gallery.header_image_filename
    gallery_repo.update(db, gallery, header_image_filename=filename)
    realtime_publish_admin("gallery", gallery_id)

    if old_filename:
        try:
            os.remove(os.path.join(dst_dir, old_filename))
        except OSError:
            pass


def delete_image(db: Session, image_id: str) -> None:
    """Delete a photo (also how a pending client upload is rejected). The row stays, marked; the
    files leave the public folders right away and are erased once the trash retention is over."""
    image = image_repo.get_by_id(db, image_id)
    if not image:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")
    gallery_id = image.gallery_id
    image_repo.soft_delete(db, image)
    trash_task.submit_sweep()
    realtime_publish(gallery_id, "image", image_id=image_id)


def reprocess_image(db: Session, image_id: str) -> Image:
    """Render a photo's previews again from its original: the way out for one that failed (the
    process was killed, the disk was full, …). No-op for videos and photos already in the queue."""
    image = image_repo.get_by_id(db, image_id)
    if not image:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")
    if image.is_video or image.processing_status == "pending":
        return image
    image = image_repo.update_fields(db, image, processing_status="pending", processing_attempts=0)
    submit_image_processing(image.id, image.gallery_id, image.stored_filename)
    db.refresh(image)
    realtime_publish(image.gallery_id, "image", image_id=image_id)
    return image


def approve_image(db: Session, image_id: str) -> Image:
    """Approve a pending client upload so it becomes public. No-op if already approved."""
    image = image_repo.get_by_id(db, image_id)
    if not image:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")
    if image.moderation_status != "approved":
        image = image_repo.update_fields(db, image, moderation_status="approved")
        try:
            activity_repo.log(db, image.gallery_id, "approved", "admin", image_id=image_id)
        except Exception:
            pass
        # Now visible to the public room — let viewers refetch and pick it up.
        realtime_publish(image.gallery_id, "image", image_id=image_id)
    return image


def approve_images(db: Session, gallery_id: str, image_ids: list[str]) -> int:
    """Bulk-approve pending uploads in a gallery. Returns the number actually flipped."""
    n = image_repo.bulk_approve(db, gallery_id, image_ids)
    if n:
        try:
            activity_repo.log(db, gallery_id, "approved", "admin", meta={"count": n})
        except Exception:
            pass
        realtime_publish(gallery_id, "image")
    return n


def reorder_images(db: Session, gallery_id: str, image_ids: list[str]) -> None:
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    image_repo.set_sort_orders(db, gallery_id, image_ids)
    realtime_publish(gallery_id, "image")


def public_set_flag(
    db: Session, gallery: Gallery, image_id: str, flag: str, reviewer_name: str = "client"
) -> Image:
    if not gallery_service.review_active(gallery):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Gallery is not in collaboration mode")
    if not gallery.color_flags_enabled:
        raise CodedHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            code="flags_disabled",
            detail="Ratings are not enabled for this gallery",
        )
    image = image_repo.get_by_id(db, image_id)
    if not image or image.gallery_id != gallery.id or image.moderation_status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")
    updated = image_repo.update_fields(db, image, color_flag=flag)
    try:
        activity_repo.log(db, gallery.id, "flagged", reviewer_name, image_id=image_id, meta={"flag": flag})
    except Exception:
        pass
    notification_service.enqueue(db, gallery.id, "flag", reviewer_name, meta={"image_id": image_id, "flag": flag})
    realtime_publish(gallery.id, "flag", image_id=image_id)
    return updated


def public_set_rating(
    db: Session, gallery: Gallery, image_id: str, rating: int, reviewer_name: str = "client"
) -> Image:
    """Set the shared 1–5 star rating (0 clears) — the stars-mode parallel to public_set_flag.
    Rides the same activity/notification/realtime channel so the grid invalidates identically."""
    if not gallery_service.review_active(gallery):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Gallery is not in collaboration mode")
    # color_flags_enabled is the generic per-gallery "ratings enabled" gate in every rating mode.
    if not gallery.color_flags_enabled:
        raise CodedHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            code="flags_disabled",
            detail="Ratings are not enabled for this gallery",
        )
    image = image_repo.get_by_id(db, image_id)
    if not image or image.gallery_id != gallery.id or image.moderation_status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")
    updated = image_repo.update_fields(db, image, rating=rating)
    try:
        activity_repo.log(db, gallery.id, "rated", reviewer_name, image_id=image_id, meta={"rating": rating})
    except Exception:
        pass
    notification_service.enqueue(db, gallery.id, "flag", reviewer_name, meta={"image_id": image_id, "rating": rating})
    realtime_publish(gallery.id, "flag", image_id=image_id)
    return updated


def public_toggle_like(db: Session, gallery: Gallery, image_id: str, reviewer_name: str) -> Image:
    """Toggle this reviewer's like (one like per person). Notifies / logs only when liking,
    not on un-like, to avoid noise."""
    if not gallery_service.review_active(gallery):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Gallery is not in collaboration mode")
    if not gallery.likes_enabled:
        raise CodedHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            code="likes_disabled",
            detail="Likes are not enabled for this gallery",
        )
    image = image_repo.get_by_id(db, image_id)
    if not image or image.gallery_id != gallery.id or image.moderation_status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")
    liked = like_repo.toggle(db, image_id, gallery.id, reviewer_name)
    if liked:
        try:
            activity_repo.log(db, gallery.id, "liked", reviewer_name, image_id=image_id)
        except Exception:
            pass
        notification_service.enqueue(db, gallery.id, "flag", reviewer_name, meta={"image_id": image_id})
    realtime_publish(gallery.id, "flag", image_id=image_id)
    return db.get(Image, image_id)
