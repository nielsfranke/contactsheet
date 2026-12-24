# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

from datetime import datetime, timezone

from sqlalchemy import Row, func, select
from sqlalchemy import update as sa_update
from sqlalchemy.orm import Session

from app.models.activity import Activity
from app.models.comment import Comment
from app.models.gallery import Gallery
from app.models.image import Image
from app.repositories.image_repo import MANUAL_ORDER


def _now() -> datetime:
    return datetime.now(timezone.utc)


def get_all_active(db: Session) -> list[Gallery]:
    return db.execute(
        select(Gallery).where(Gallery.deleted_at.is_(None)).order_by(Gallery.sort_order)
    ).scalars().all()


def get_by_id(db: Session, gallery_id: str) -> Gallery | None:
    return db.execute(
        select(Gallery).where(Gallery.id == gallery_id, Gallery.deleted_at.is_(None))
    ).scalar_one_or_none()


def get_by_share_token(db: Session, share_token: str) -> Gallery | None:
    return db.execute(
        select(Gallery).where(Gallery.share_token == share_token, Gallery.deleted_at.is_(None))
    ).scalar_one_or_none()


def share_token_exists(db: Session, token: str, exclude_id: str | None = None) -> bool:
    """Whether any gallery (including soft-deleted ones, since the column's unique
    constraint covers them) already uses this share token."""
    stmt = select(Gallery.id).where(Gallery.share_token == token)
    if exclude_id:
        stmt = stmt.where(Gallery.id != exclude_id)
    return db.execute(stmt.limit(1)).scalar_one_or_none() is not None


def get_children(db: Session, parent_id: str) -> list[Gallery]:
    return db.execute(
        select(Gallery).where(Gallery.parent_id == parent_id, Gallery.deleted_at.is_(None))
    ).scalars().all()


def get_descendants(db: Session, gallery_id: str) -> list[Gallery]:
    """Every live descendant of a gallery (unlimited nesting), excluding the gallery itself.

    Same BFS frontier walk as soft_delete / descendant_ids — used to cascade settings to the
    whole subtree, not just direct children."""
    descendants: list[Gallery] = []
    frontier = [gallery_id]
    while frontier:
        children = db.execute(
            select(Gallery).where(Gallery.parent_id.in_(frontier), Gallery.deleted_at.is_(None))
        ).scalars().all()
        descendants.extend(children)
        frontier = [child.id for child in children]
    return descendants


def create(db: Session, **kwargs) -> Gallery:
    gallery = Gallery(**kwargs)
    db.add(gallery)
    db.commit()
    db.refresh(gallery)
    return gallery


def update(db: Session, gallery: Gallery, **kwargs) -> Gallery:
    for key, value in kwargs.items():
        setattr(gallery, key, value)
    gallery.updated_at = _now()
    db.commit()
    db.refresh(gallery)
    return gallery


def bulk_update(db: Session, gallery_ids: list[str], **kwargs) -> None:
    """Apply the same field values to many galleries (settings cascade) — one UPDATE, one commit,
    instead of a commit + refresh per row."""
    if not gallery_ids:
        return
    db.execute(
        sa_update(Gallery)
        .where(Gallery.id.in_(gallery_ids))
        .values(updated_at=_now(), **kwargs)
        .execution_options(synchronize_session=False)
    )
    db.commit()


def _mark_deleted(gallery: Gallery, now: datetime) -> None:
    gallery.deleted_at = now
    gallery.updated_at = now
    # Set when it has been deleted before and was brought back since: the files are public again.
    gallery.files_trashed_at = None


def soft_delete(db: Session, gallery: Gallery) -> Gallery:
    now = _now()
    _mark_deleted(gallery, now)
    # Cascade to the entire subtree (nesting is unlimited), not just direct children, so no
    # descendant is left live and reachable via its own share token after the parent is deleted.
    frontier = [gallery.id]
    while frontier:
        children = db.execute(
            select(Gallery).where(Gallery.parent_id.in_(frontier), Gallery.deleted_at.is_(None))
        ).scalars().all()
        frontier = []
        for child in children:
            _mark_deleted(child, now)
            frontier.append(child.id)
    db.commit()
    return gallery


def deleted_with_files(db: Session, *, recheck: bool = False) -> list[Row]:
    """(id, files_trashed_at) of deleted galleries whose files are still at their public path; with
    ``recheck`` of all deleted galleries (see tasks/trash_task.py)."""
    query = select(Gallery.id, Gallery.files_trashed_at).where(Gallery.deleted_at.isnot(None))
    if not recheck:
        query = query.where(Gallery.files_trashed_at.is_(None))
    return list(db.execute(query).all())


def live_ids(db: Session) -> set[str]:
    return set(db.execute(select(Gallery.id).where(Gallery.deleted_at.is_(None))).scalars())


def mark_files_trashed(db: Session, gallery_id: str) -> None:
    db.execute(
        sa_update(Gallery)
        .where(Gallery.id == gallery_id)
        .values(files_trashed_at=_now(), updated_at=Gallery.updated_at)
    )
    db.commit()


def get_by_ids(db: Session, gallery_ids: list[str]) -> dict[str, Gallery]:
    """Fetch galleries by id as an id→Gallery map (for attaching gallery context to search hits)."""
    if not gallery_ids:
        return {}
    rows = db.execute(select(Gallery).where(Gallery.id.in_(gallery_ids))).scalars().all()
    return {g.id: g for g in rows}


def descendant_ids(db: Session, gallery_id: str) -> list[str]:
    """The gallery's id plus every live descendant's id (unlimited nesting), via the same
    frontier walk as soft_delete. Used to scope a semantic search to a gallery subtree."""
    ids = [gallery_id]
    frontier = [gallery_id]
    while frontier:
        children = db.execute(
            select(Gallery.id).where(
                Gallery.parent_id.in_(frontier), Gallery.deleted_at.is_(None)
            )
        ).scalars().all()
        frontier = list(children)
        ids.extend(frontier)
    return ids


def count_images(db: Session, gallery_id: str, only_approved: bool = False) -> int:
    stmt = select(func.count()).where(Image.gallery_id == gallery_id, Image.deleted_at.is_(None))
    if only_approved:
        stmt = stmt.where(Image.moderation_status == "approved")
    return db.execute(stmt).scalar_one()


def _cover_candidate(only_approved: bool) -> list:
    """What an automatic cover needs: a rendered still photo. One that failed or is still being
    processed has no thumbnail, and a video never gets one; the next photo takes its place."""
    where = [
        Image.deleted_at.is_(None),
        Image.processing_status == "done",
        Image.is_video.is_(False),
    ]
    if only_approved:
        where.append(Image.moderation_status == "approved")
    return where


def _usable_pin(image: Image | None, gallery_id: str) -> bool:
    """Whether a pinned cover photo can serve. Bound to its gallery: a pin that was moved elsewhere
    falls through to the auto cover instead of pointing at a rendition path under the wrong gallery
    id. A failed one falls through too, one still being processed is worth the wait."""
    return (
        image is not None
        and image.gallery_id == gallery_id
        and image.processing_status in ("done", "pending")
        and not image.is_video
    )


def get_cover_image(db: Session, gallery: Gallery, only_approved: bool = False) -> Image | None:
    if gallery.cover_image_id:
        stmt = select(Image).where(Image.id == gallery.cover_image_id, Image.deleted_at.is_(None))
        if only_approved:
            stmt = stmt.where(Image.moderation_status == "approved")
        img = db.execute(stmt).scalar_one_or_none()
        if _usable_pin(img, gallery.id):
            return img
    return db.execute(
        select(Image)
        .where(Image.gallery_id == gallery.id, *_cover_candidate(only_approved))
        .order_by(*MANUAL_ORDER)
        .limit(1)
    ).scalar_one_or_none()


def get_auto_header_candidates(db: Session, gallery_id: str) -> list[tuple[str, str]]:
    """Eligible still photos for an auto-header as (id, stored_filename), ordered by sort_order.
    Public-safe: approved + fully processed + non-video only (a container yields an empty list)."""
    rows = db.execute(
        select(Image.id, Image.stored_filename)
        .where(Image.gallery_id == gallery_id, *_cover_candidate(only_approved=True))
        .order_by(*MANUAL_ORDER)
    ).all()
    return [(r[0], r[1]) for r in rows]


def batch_image_counts(
    db: Session, gallery_ids: list[str], only_approved: bool = False
) -> dict[str, int]:
    if not gallery_ids:
        return {}
    stmt = (
        select(Image.gallery_id, func.count())
        .where(Image.gallery_id.in_(gallery_ids), Image.deleted_at.is_(None))
    )
    if only_approved:
        stmt = stmt.where(Image.moderation_status == "approved")
    rows = db.execute(stmt.group_by(Image.gallery_id)).all()
    return {row[0]: row[1] for row in rows}


def batch_cover_images(db: Session, galleries: list[Gallery], only_approved: bool = False) -> dict[str, Image]:
    """`get_cover_image` for many galleries at once (the admin tree)."""
    if not galleries:
        return {}
    result: dict[str, Image] = {}

    # Galleries with an explicit cover_image_id pinned
    pinned = {g.id: g.cover_image_id for g in galleries if g.cover_image_id}
    if pinned:
        stmt = select(Image).where(Image.id.in_(pinned.values()), Image.deleted_at.is_(None))
        if only_approved:
            stmt = stmt.where(Image.moderation_status == "approved")
        img_by_id = {img.id: img for img in db.execute(stmt).scalars().all()}
        for gid, img_id in pinned.items():
            if _usable_pin(img_by_id.get(img_id), gid):
                result[gid] = img_by_id[img_id]

    auto_ids = [g.id for g in galleries if g.id not in result]
    first = _first_done_images(db, auto_ids, only_approved)
    # Leaving videos out up front would cost the covering index (ix_images_live) for every gallery;
    # only the few that start with one are asked again.
    starts_with_video = [gid for gid, img in first.items() if img.is_video]
    for gid in starts_with_video:
        del first[gid]
    if starts_with_video:
        first.update(_first_done_images(db, starts_with_video, only_approved, skip_videos=True))
    result.update(first)
    return result


def _first_done_images(
    db: Session, gallery_ids: list[str], only_approved: bool, skip_videos: bool = False
) -> dict[str, Image]:
    """The first finished item of each gallery in manual order."""
    if not gallery_ids:
        return {}
    where = [
        Image.gallery_id.in_(gallery_ids),
        Image.deleted_at.is_(None),
        Image.processing_status == "done",
    ]
    if only_approved:
        where.append(Image.moderation_status == "approved")
    if skip_videos:
        where.append(Image.is_video.is_(False))
    sub = (
        select(Image.gallery_id, func.min(Image.sort_order).label("min_sort"))
        .where(*where)
        .group_by(Image.gallery_id)
        .subquery()
    )
    rows = db.execute(
        select(Image)
        .join(sub, (Image.gallery_id == sub.c.gallery_id) & (Image.sort_order == sub.c.min_sort))
        .where(*where)
        .order_by(*MANUAL_ORDER)
    ).scalars().all()
    first: dict[str, Image] = {}
    for img in rows:
        first.setdefault(img.gallery_id, img)  # two photos on one position: same pick as the listing
    return first


def empty(db: Session, gallery: Gallery) -> None:
    now = _now()

    def _delete_images(gallery_id: str) -> None:
        images = db.execute(
            select(Image).where(Image.gallery_id == gallery_id, Image.deleted_at.is_(None))
        ).scalars().all()
        for img in images:
            img.deleted_at = now
            img.files_trashed_at = None  # see image_repo.soft_delete

    # Soft-delete this gallery's own images, then cascade to the entire descendant subtree
    # (nesting is unlimited) so no grandchild gallery is left live after the parent is emptied.
    # Mirrors soft_delete's BFS — the only difference is this gallery itself stays live.
    _delete_images(gallery.id)
    frontier = [gallery.id]
    while frontier:
        children = db.execute(
            select(Gallery).where(Gallery.parent_id.in_(frontier), Gallery.deleted_at.is_(None))
        ).scalars().all()
        frontier = []
        for child in children:
            _mark_deleted(child, now)
            _delete_images(child.id)
            frontier.append(child.id)
    db.commit()


def batch_comment_counts(db: Session, gallery_ids: list[str]) -> dict[str, int]:
    if not gallery_ids:
        return {}
    rows = db.execute(
        select(Image.gallery_id, func.count(Comment.id))
        .join(Comment, Comment.image_id == Image.id)
        .where(Image.gallery_id.in_(gallery_ids), Image.deleted_at.is_(None))
        .group_by(Image.gallery_id)
    ).all()
    return {row[0]: row[1] for row in rows}


# What counts as "the client did something" for the overview's new-activity marker: every
# client-originated action except anonymous gallery opens (a view isn't feedback, and is only
# logged with IP logging on). Admin-authored rows are excluded by author.
CLIENT_ACTIVITY_ACTIONS = (
    "flagged", "rated", "liked", "voted", "commented", "annotated", "uploaded", "downloaded", "collection",
)
_ADMIN_AUTHORS = ("Admin", "admin")


def batch_last_client_activity(db: Session, gallery_ids: list[str]) -> dict[str, datetime]:
    """Newest client activity per gallery (one grouped query over the activities index)."""
    if not gallery_ids:
        return {}
    rows = db.execute(
        select(Activity.gallery_id, func.max(Activity.created_at))
        .where(
            Activity.gallery_id.in_(gallery_ids),
            Activity.action.in_(CLIENT_ACTIVITY_ACTIONS),
            Activity.author.not_in(_ADMIN_AUTHORS),
        )
        .group_by(Activity.gallery_id)
    ).all()
    # func.max bypasses the UTCDateTime decorator → SQLite hands back a naive string/datetime.
    out: dict[str, datetime] = {}
    for gid, ts in rows:
        if ts is None:
            continue
        if isinstance(ts, str):
            ts = datetime.fromisoformat(ts)
        out[gid] = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    return out


def mark_seen(db: Session, gallery: Gallery) -> None:
    """Stamp admin_seen_at without bumping updated_at (opening a gallery isn't an edit)."""
    db.execute(
        sa_update(Gallery)
        .where(Gallery.id == gallery.id)
        .values(admin_seen_at=datetime.now(timezone.utc), updated_at=Gallery.updated_at)
    )
    db.commit()


def get_flagged_images(db: Session, gallery_id: str, flag: str | None = None) -> list[Image]:
    """Return non-deleted images with a color_flag set. Optionally filter by specific flag."""
    stmt = select(Image).where(
        Image.gallery_id == gallery_id,
        Image.deleted_at.is_(None),
        Image.color_flag != "none",
    )
    if flag:
        stmt = stmt.where(Image.color_flag == flag)
    return db.execute(stmt.order_by(*MANUAL_ORDER)).scalars().all()
