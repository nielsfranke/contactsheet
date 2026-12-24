# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

from datetime import datetime, timezone

from sqlalchemy import Row, func, or_, select, update
from sqlalchemy.orm import Session, aliased

from app.models.gallery import Gallery
from app.models.image import Image

# IPTC value fields searched by the "All Photos" filter — the editorial text a photographer writes
# (Lightroom/Bridge). Keys are deliberately excluded (see _iptc_search_expr) so a query for a word
# like "title" or "city" doesn't match every tagged photo.
_IPTC_SEARCH_FIELDS = (
    "title", "headline", "description", "keywords",
    "creator", "credit", "copyright", "city", "state", "country",
)


def _iptc_search_expr():
    """A lowercased, space-joined string of the IPTC *values* (not the JSON keys), so a filename/
    keyword filter matches what the photographer actually wrote. `keywords` is an array; json_extract
    returns it as text, which substring-matches fine."""
    joined = func.coalesce(func.json_extract(Image.iptc_data, f"$.{_IPTC_SEARCH_FIELDS[0]}"), "")
    for field in _IPTC_SEARCH_FIELDS[1:]:
        joined = joined.op("||")(" ").op("||")(
            func.coalesce(func.json_extract(Image.iptc_data, f"$.{field}"), "")
        )
    return func.lower(joined)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# Manual gallery order. `sort_order` alone isn't enough: older galleries can hold two photos on the
# same position, and SQLite then returns them in whatever order it likes.
MANUAL_ORDER = (Image.sort_order, Image.created_at, Image.id)


def append_position(gallery_id: str):
    """SQL expression for the position after the gallery's last photo, for use as a `sort_order`
    value. Evaluated inside the INSERT/UPDATE, so parallel uploads can't end up on the same one.
    (The number of photos is no substitute: after a delete it points at a position still in use.)"""
    other = aliased(Image)
    return (
        select(func.coalesce(func.max(other.sort_order), -1) + 1)
        .where(other.gallery_id == gallery_id, other.deleted_at.is_(None))
        .scalar_subquery()
    )


def next_position(db: Session, gallery_id: str) -> int:
    return db.execute(select(append_position(gallery_id))).scalar_one()


def get_by_gallery(db: Session, gallery_id: str, only_approved: bool = False) -> list[Image]:
    stmt = select(Image).where(Image.gallery_id == gallery_id, Image.deleted_at.is_(None))
    if only_approved:
        stmt = stmt.where(Image.moderation_status == "approved")
    return db.execute(stmt.order_by(*MANUAL_ORDER)).scalars().all()


def count_by_gallery(db: Session, gallery_id: str, only_approved: bool = False) -> int:
    """Live (non-deleted) image count for a gallery — a COUNT(*), not a full row load."""
    stmt = select(func.count()).select_from(Image).where(
        Image.gallery_id == gallery_id, Image.deleted_at.is_(None)
    )
    if only_approved:
        stmt = stmt.where(Image.moderation_status == "approved")
    return db.execute(stmt).scalar_one()


def filename_counts(db: Session, gallery_id: str, names: list[str]) -> dict[str, int]:
    """For the upload duplicate check: how many live (non-deleted) images in this gallery already
    carry each of the given `original_filename`s. Only names with a match appear in the result.
    Moderation-agnostic — the admin who's uploading sees pending client uploads too."""
    if not names:
        return {}
    rows = db.execute(
        select(Image.original_filename, func.count())
        .where(
            Image.gallery_id == gallery_id,
            Image.deleted_at.is_(None),
            Image.original_filename.in_(names),
        )
        .group_by(Image.original_filename)
    ).all()
    return {name: int(count) for name, count in rows}


def live_by_filename(db: Session, gallery_id: str, filename: str) -> list[Image]:
    """Live images in a gallery matching an exact `original_filename`, newest first. Drives the
    `replace` upload action: overwrite the newest match, soft-delete any older same-name siblings."""
    return list(
        db.execute(
            select(Image)
            .where(
                Image.gallery_id == gallery_id,
                Image.deleted_at.is_(None),
                Image.original_filename == filename,
            )
            .order_by(Image.created_at.desc(), Image.id)
        ).scalars().all()
    )


def live_filenames(db: Session, gallery_id: str) -> set[str]:
    """The set of live `original_filename`s in a gallery — used to pick the next free `_vN` name."""
    rows = db.execute(
        select(Image.original_filename).where(
            Image.gallery_id == gallery_id, Image.deleted_at.is_(None)
        )
    ).scalars().all()
    return {r for r in rows if r}


def get_by_id(db: Session, image_id: str) -> Image | None:
    return db.execute(
        select(Image).where(Image.id == image_id, Image.deleted_at.is_(None))
    ).scalar_one_or_none()


def create(db: Session, **kwargs) -> Image:
    image = Image(**kwargs)
    db.add(image)
    db.commit()
    db.refresh(image)
    return image


def increment_likes(db: Session, image_id: str) -> Image:
    db.execute(update(Image).where(Image.id == image_id).values(likes=Image.likes + 1))
    db.commit()
    return db.get(Image, image_id)


def bulk_approve(db: Session, gallery_id: str, image_ids: list[str]) -> int:
    """Flip pending client uploads in this gallery to approved — one UPDATE, one commit.
    Returns the number of rows actually changed (already-approved / foreign / deleted ids are
    filtered by the WHERE, mirroring the per-row checks of the old loop)."""
    if not image_ids:
        return 0
    result = db.execute(
        update(Image)
        .where(
            Image.id.in_(image_ids),
            Image.gallery_id == gallery_id,
            Image.deleted_at.is_(None),
            Image.moderation_status != "approved",
        )
        .values(moderation_status="approved")
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount


def update_fields(db: Session, image: Image, **kwargs) -> Image:
    for key, value in kwargs.items():
        setattr(image, key, value)
    db.commit()
    db.refresh(image)
    return image


def soft_delete(db: Session, image: Image) -> Image:
    image.deleted_at = _now()
    # Set when it has been deleted before and was brought back since: the files are public again.
    image.files_trashed_at = None
    db.commit()
    return image


def deleted_with_files(db: Session, *, recheck: bool = False) -> list[Row]:
    """(id, gallery_id, stored_filename, files_trashed_at) of deleted photos whose files are still at
    their public path, grouped by gallery; with ``recheck`` of all deleted photos (see
    tasks/trash_task.py)."""
    query = (
        select(Image.id, Image.gallery_id, Image.stored_filename, Image.files_trashed_at)
        .where(Image.deleted_at.isnot(None))
        .order_by(Image.gallery_id)
    )
    if not recheck:
        query = query.where(Image.files_trashed_at.is_(None))
    return list(db.execute(query).all())


def mark_files_trashed(db: Session, image_ids: list[str]) -> None:
    now = _now()
    for start in range(0, len(image_ids), 500):  # stay below SQLite's bound-variable limit
        db.execute(
            update(Image)
            .where(Image.id.in_(image_ids[start:start + 500]))
            .values(files_trashed_at=now)
            .execution_options(synchronize_session=False)
        )
    db.commit()


def live_stored_files(db: Session) -> dict[str, str]:
    """stored_filename → gallery_id of every live photo in a live gallery."""
    rows = db.execute(
        select(Image.stored_filename, Image.gallery_id)
        .join(Gallery, Gallery.id == Image.gallery_id)
        .where(Image.deleted_at.is_(None), Gallery.deleted_at.is_(None))
    ).all()
    return {stored_filename: gallery_id for stored_filename, gallery_id in rows}


def set_sort_orders(db: Session, gallery_id: str, ordered_ids: list[str]) -> None:
    """Bulk-update sort_order for a list of image IDs in the given order."""
    for i, image_id in enumerate(ordered_ids):
        db.execute(
            update(Image)
            .where(Image.id == image_id, Image.gallery_id == gallery_id)
            .values(sort_order=i)
        )
    db.commit()


def begin_processing(db: Session, image_id: str) -> None:
    """Count a rendering attempt before it starts, so a photo that kills the process is recognised
    after the restart (see image_processing.requeue_pending)."""
    db.execute(
        update(Image)
        .where(Image.id == image_id)
        .values(processing_attempts=Image.processing_attempts + 1)
    )
    db.commit()


def finish_processing(
    db: Session,
    image_id: str,
    *,
    gallery_id: str,
    stored_filename: str,
    width: int | None,
    height: int | None,
    exif_data: str | None,
    iptc_data: str | None,
    status: str,
) -> bool:
    """Record the outcome of rendering `stored_filename` in `gallery_id`. Returns False, changing
    nothing, when the photo has been replaced, moved or deleted since: the renditions just written
    then belong to nobody."""
    result = db.execute(
        update(Image)
        .where(
            Image.id == image_id,
            Image.gallery_id == gallery_id,
            Image.stored_filename == stored_filename,
            Image.deleted_at.is_(None),
            Image.gallery_id.in_(select(Gallery.id).where(Gallery.deleted_at.is_(None))),
        )
        .values(
            width=width,
            height=height,
            exif_data=exif_data,
            iptc_data=iptc_data,
            processing_status=status,
            processing_attempts=0,
        )
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount > 0


def set_processing_error(db: Session, image_id: str, stored_filename: str) -> None:
    """Mark the photo failed, unless it was replaced by another file in the meantime."""
    db.execute(
        update(Image)
        .where(Image.id == image_id, Image.stored_filename == stored_filename)
        .values(processing_status="error")
    )
    db.commit()


def _live_pending():
    """Photos waiting for renditions that can still get them (not deleted, gallery not deleted)."""
    return (
        Image.processing_status == "pending",
        Image.is_video.is_(False),
        Image.deleted_at.is_(None),
        Image.gallery_id.in_(select(Gallery.id).where(Gallery.deleted_at.is_(None))),
    )


def fail_exhausted_pending(db: Session, max_attempts: int) -> int:
    """Give up on pending photos whose rendering was started `max_attempts` times without ever
    finishing. Returns how many."""
    result = db.execute(
        update(Image)
        .where(*_live_pending(), Image.processing_attempts >= max_attempts)
        .values(processing_status="error")
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return result.rowcount


def pending_for_processing(db: Session) -> list[Row]:
    """(id, gallery_id, stored_filename) of photos still waiting for renditions. Never-started ones
    first, so a photo that crashes the process can't hold up the others."""
    return list(db.execute(
        select(Image.id, Image.gallery_id, Image.stored_filename)
        .where(*_live_pending())
        .order_by(Image.processing_attempts, Image.created_at)
    ).all())


def get_many(db: Session, image_ids: list[str]) -> dict[str, Image]:
    """Fetch live images by id, returned as an id→Image map (order-free; caller re-orders)."""
    if not image_ids:
        return {}
    rows = db.execute(
        select(Image).where(Image.id.in_(image_ids), Image.deleted_at.is_(None))
    ).scalars().all()
    return {img.id: img for img in rows}


def ids_needing_embedding(db: Session) -> list[str]:
    """IDs of indexable images not yet embedded (status pending/error). "Indexable" = live, non-video,
    AND in a live gallery — a soft-deleted gallery keeps its image rows (their own deleted_at stays
    NULL) but its files are gone, so those must be excluded or they'd fail forever. Drives the
    backfill when search is first enabled or the encoder model changes."""
    stmt = (
        select(Image.id)
        .join(Gallery, Gallery.id == Image.gallery_id)
        .where(
            Image.deleted_at.is_(None),
            Gallery.deleted_at.is_(None),
            Image.is_video.is_(False),
            Image.embedding_status.in_(("pending", "error")),
        )
    )
    return list(db.execute(stmt).scalars().all())


def set_embedding_status(db: Session, image_id: str, status: str) -> None:
    db.execute(
        update(Image).where(Image.id == image_id).values(embedding_status=status)
    )
    db.commit()


def list_all(
    db: Session, sort: str, direction: str, limit: int, offset: int, name_filter: str | None = None
) -> tuple[list[Image], int]:
    """A page of every photo across live galleries (the cross-gallery "All Photos" browser).
    Non-video, live images in live galleries. `sort` is "date" (added) or "name"; `name_filter`
    narrows by **filename, gallery name, or IPTC metadata** (keywords/caption/title/location/creator)
    — the fallback "search" when semantic search is off. Returns (page items, total count). A
    secondary id ordering keeps pagination stable across pages."""
    order_col = {"date": Image.created_at, "name": Image.original_filename}.get(
        sort, Image.created_at
    )
    ordering = order_col.asc() if direction == "asc" else order_col.desc()

    where = [
        Image.deleted_at.is_(None),
        Gallery.deleted_at.is_(None),
        Image.is_video.is_(False),
    ]
    if name_filter:
        needle = name_filter.lower()
        where.append(
            or_(
                func.lower(Image.original_filename).contains(needle),
                func.lower(Gallery.name).contains(needle),
                _iptc_search_expr().contains(needle),
            )
        )
    where = tuple(where)
    total = int(
        db.execute(
            select(func.count())
            .select_from(Image)
            .join(Gallery, Gallery.id == Image.gallery_id)
            .where(*where)
        ).scalar_one()
    )
    items = list(
        db.execute(
            select(Image)
            .join(Gallery, Gallery.id == Image.gallery_id)
            .where(*where)
            .order_by(ordering, Image.id)
            .limit(limit)
            .offset(offset)
        ).scalars().all()
    )
    return items, total


def embedding_status_counts(db: Session) -> dict[str, int]:
    """Indexable-image counts grouped by embedding_status (for the search settings panel). Scoped
    to live images in live galleries, so orphan rows from a soft-deleted gallery don't inflate the
    'failed' tally."""
    rows = db.execute(
        select(Image.embedding_status, func.count())
        .join(Gallery, Gallery.id == Image.gallery_id)
        .where(Image.deleted_at.is_(None), Gallery.deleted_at.is_(None), Image.is_video.is_(False))
        .group_by(Image.embedding_status)
    ).all()
    return {status: int(count) for status, count in rows}


def reset_embedding_status(db: Session) -> None:
    """Mark every live, non-video image as needing (re)indexing; videos become 'skipped'.
    Used when the encoder model changes so the whole library is re-embedded."""
    live_galleries = select(Gallery.id).where(Gallery.deleted_at.is_(None))
    db.execute(
        update(Image)
        .where(
            Image.deleted_at.is_(None),
            Image.is_video.is_(False),
            Image.gallery_id.in_(live_galleries),
        )
        .values(embedding_status="pending")
    )
    db.execute(
        update(Image).where(Image.is_video.is_(True)).values(embedding_status="skipped")
    )
    db.commit()
