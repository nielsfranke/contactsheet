# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

import hashlib
import json
import os
import re
import secrets
import string
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.config import settings as app_config
from app.errors import CodedHTTPException

from app.auth.password import hash_password
from app.models.gallery import Gallery
from app.realtime import publish_admin as realtime_publish_admin
from app.repositories import gallery_repo
from app.repositories import activity_repo
from app.repositories import analytics_repo
from app.repositories import comment_repo
from app.repositories import image_repo
from app.repositories import settings_repo
from app.schemas.gallery import (
    GalleryCreate,
    GalleryDerive,
    GalleryMetaResponse,
    GalleryPublicResponse,
    GalleryResponse,
    GalleryUpdate,
    SubGalleryNavItem,
)
from app.schemas.watermark import WatermarkSettings
from app.services import watermark_service
from app.storage import og_cache
from app.storage.base import StorageProvider
from app.tasks import trash_task
from app.zip_selection import ZipSelection

# URL-safe slug: 3–80 chars, lowercase alphanumerics + hyphens, no leading/trailing hyphen.
_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,78}[a-z0-9])?$")
_RANDOM_ALPHABET = string.ascii_lowercase + string.digits
# 12 chars over a 36-symbol alphabet ≈ 62 bits of entropy — enough that an unlisted (password-less)
# gallery URL can't be brute-force-enumerated. Lookups match the token string verbatim and the
# column holds up to 80 chars, so older 8-char tokens already issued keep working unchanged.
_TOKEN_LENGTH = 12


def _random_token(db: Session, exclude_id: str | None = None) -> str:
    """A short, unique, URL-safe share token (12 chars)."""
    while True:
        token = "".join(secrets.choice(_RANDOM_ALPHABET) for _ in range(_TOKEN_LENGTH))
        if not gallery_repo.share_token_exists(db, token, exclude_id):
            return token


# Fields copied straight from GalleryUpdate to the model when not None.
_PASSTHROUGH_UPDATE_FIELDS = (
    "mode", "client_mode_switch_enabled",
    "layout", "sort_order", "downloads_enabled", "enable_team_voting",
    "opener_font", "opener_font_size", "opener_title_position",
    "opener_scrim", "opener_title_shadow",
    "preview_size", "preview_spacing",
    "preview_corners", "bg_brightness",
    "color_flags_enabled", "likes_enabled", "comments_enabled", "annotations_enabled",
    "sets_enabled", "client_upload_enabled", "client_upload_moderation",
    "client_upload_large_files",
    "show_filename", "show_filename_lightbox", "show_exif", "show_iptc",
    "hide_parent_nav",
)

# Subset cascaded to sub-galleries via apply_to_subgalleries (look & behaviour, not identity).
# hide_parent_nav cascades so a container can scope all its sub-galleries in one action.
# `mode` is deliberately EXCLUDED: applying settings to a subtree must never flip a child's mode —
# a container holds mixed Review + Showcase sub-galleries (e.g. "Work in Progress" review folders
# next to a "Final Deliveries" showcase), and "apply to all" should only propagate look & behaviour.
# See docs/proposals/gallery-per-container-mode-presets.md.
# `sort_order` is the sibling rank (identity, like the name) — cascading it would give every
# descendant the same rank and scramble their ordering.
# `client_upload_large_files` relaxes a security boundary (PSD/TIFF decoders + multi-GB caps for
# anonymous uploaders), so like the password it stays a deliberate per-gallery choice: never
# cascaded, and (being absent here) never inherited by new sub-galleries either.
_CASCADE_FIELDS = (frozenset(_PASSTHROUGH_UPDATE_FIELDS) | {"bg_dimmed_color", "expires_at"}) - {
    "mode", "sort_order", "client_upload_large_files",
}

# Copied from the parent when a sub-gallery is created (sort_order ranks siblings, so not that).
# hide_parent_nav is excluded — a new sub-gallery shouldn't silently inherit standalone scoping.
# `mode` IS inherited here (a new sub-gallery defaults to its parent's mode) even though it is not
# cascaded — creation and cascade are intentionally different for mode.
_INHERIT_CREATE_FIELDS = (_CASCADE_FIELDS | {"mode"}) - {"hide_parent_nav"}

# Fields a mode preset (app_settings.preset_*) may default at gallery creation.
# Mirrors schemas.settings.GalleryPreset.
_PRESET_FIELDS = frozenset({
    "layout", "opener_font", "opener_font_size", "opener_title_position",
    "opener_scrim", "opener_title_shadow",
    "preview_size", "preview_spacing",
    "preview_corners", "bg_brightness", "bg_dimmed_color",
    "downloads_enabled", "client_mode_switch_enabled", "enable_team_voting", "color_flags_enabled",
    "likes_enabled", "comments_enabled", "annotations_enabled", "sets_enabled",
    "show_filename", "show_filename_lightbox", "show_exif", "show_iptc",
})

# Inherited fields a mode preset can't express (client upload, moderation, expiry): properties of
# the job, not of Review vs Showcase. A divergent-mode sub-gallery still copies these from its
# parent — otherwise they'd silently fall back to their column defaults (off / no expiry).
_MODE_INDEPENDENT_INHERIT_FIELDS = _INHERIT_CREATE_FIELDS - _PRESET_FIELDS - {"mode"}


def _resolve_create_defaults(db: Session, data: GalleryCreate, parent: Gallery | None) -> dict:
    """Look & behaviour for a new gallery, for fields the request didn't set explicitly.

    Sub-galleries copy their parent's look & behaviour — UNLESS created with an explicit mode that
    differs from the parent's, in which case the parent's (other-mode) look doesn't fit and we
    fall back to the instance standard preset for the chosen mode, exactly like a top-level gallery
    (mode-independent fields — client upload, moderation, expiry — still come from the parent).
    Top-level galleries always start from the instance preset for their mode. Explicit merge only —
    never **-splat stored JSON. See docs/proposals/gallery-per-container-mode-presets.md.
    """
    explicit = data.model_fields_set
    defaults: dict = {}
    inherit_from_parent = parent is not None and (
        "mode" not in explicit or data.mode == parent.mode
    )
    if inherit_from_parent:
        for field in _INHERIT_CREATE_FIELDS:
            if field not in explicit:
                defaults[field] = getattr(parent, field)
    else:
        # Top-level, or a sub-gallery whose mode diverges from its parent. Start from the instance
        # preset for the chosen mode, then layer the parent container's own per-mode sub-gallery
        # preset on top — a folder can define its own "Showcase look" and "Review look".
        app = settings_repo.get(db)
        mode = data.mode
        preset = dict((app.preset_collaboration if mode == "collaboration" else app.preset_presentation) or {})
        if parent is not None and parent.subgallery_presets:
            preset.update(parent.subgallery_presets.get(mode) or {})
        for field in _PRESET_FIELDS:
            if field in preset and field not in explicit:
                defaults[field] = preset[field]
        if parent is not None:
            for field in _MODE_INDEPENDENT_INHERIT_FIELDS:
                if field not in explicit:
                    defaults[field] = getattr(parent, field)
    # Carry the container's per-mode sub-gallery presets down the tree so an immediate-parent lookup
    # keeps working at any nesting depth (they're not in _INHERIT_CREATE_FIELDS / _PRESET_FIELDS).
    if parent is not None and parent.subgallery_presets:
        defaults["subgallery_presets"] = parent.subgallery_presets
    return defaults


def review_active(gallery: Gallery) -> bool:
    """Whether the review write endpoints (flag/rate/like/comment) are open for this gallery.

    True for Review galleries, and for Showcase galleries whose photographer opted into the
    client mode switch — the server can't know whether an individual client has toggled the
    view, so enabling the switch opens the endpoints (same trust model as Review mode)."""
    return gallery.mode == "collaboration" or gallery.client_mode_switch_enabled


def require_review_active(gallery: Gallery) -> None:
    """Refuse a client's mark, like or comment on a gallery that isn't open for review."""
    if not review_active(gallery):
        raise CodedHTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="review_disabled",
            detail="Gallery is not in collaboration mode",
        )


def branding_assets_protected(gallery: Gallery) -> bool:
    """Whether a gallery's uploaded header/cover must go through the access-checked
    `/api/public/g/{token}/{header,cover}-image` route instead of the unauthenticated static
    `/branding` mount: **password** (a static URL opens without it) or **expiry** (it would outlive
    the gallery, 7-day nginx cache included). Downloads/watermark don't apply — these are the
    photographer's own presentation images, never a client deliverable."""
    return bool(gallery.password_hash or gallery.expires_at)


def _branding_asset_url(gallery: Gallery, kind: str, public: bool) -> str | None:
    subdir, attr = _BRANDING_KINDS[kind]
    filename = getattr(gallery, attr)
    if not filename:
        return None
    if public and gallery.share_token and branding_assets_protected(gallery):
        # `v` busts the browser cache on replacement (the filename changes per upload).
        return f"/api/public/g/{gallery.share_token}/{kind}-image?v={os.path.splitext(filename)[0][:12]}"
    return f"/branding/{subdir}/{gallery.id}/{filename}"


def _header_image_url(gallery: Gallery, public: bool = False) -> str | None:
    return _branding_asset_url(gallery, "header", public)


def _uploaded_cover_url(gallery: Gallery, public: bool = False) -> str | None:
    return _branding_asset_url(gallery, "cover", public)


def public_branding_asset_path(db: Session, share_token: str, kind: str) -> tuple[Gallery, str]:
    """(gallery, filesystem path) of a gallery's uploaded header/cover for the access-checked public
    route. 404 when unknown/absent, 410 when expired — the caller runs the password check."""
    subdir, attr = _BRANDING_KINDS[kind]
    gallery = resolve_public_gallery(db, share_token)
    filename = getattr(gallery, attr)
    path = os.path.join(app_config.branding_dir, subdir, gallery.id, filename) if filename else None
    if not path or not os.path.isfile(path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")
    return gallery, path


def media_version(stored_filename: str) -> str:
    """Short tag of a photo's current file, used in proxied URLs (`?v=`) and the watermark cache.
    The proxy addresses photos by id, and Replace keeps the id, so without it a browser would keep
    showing the old picture. Hashed because the file name itself must not reach clients (see
    `variants_protected`)."""
    return hashlib.sha1(stored_filename.encode()).hexdigest()[:10]


def proxy_media_url(gallery_token: str, image_id: str, stored_filename: str, variant: str) -> str:
    """Access-checked URL of a photo's `thumb`/`small`/`medium`/`original` on the public surface."""
    return f"/api/public/g/{gallery_token}/images/{image_id}/{variant}?v={media_version(stored_filename)}"


def _is_expired(gallery: Gallery) -> bool:
    if not gallery.expires_at:
        return False
    expires = gallery.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires < datetime.now(timezone.utc)


def variants_protected(gallery: Gallery) -> bool:
    """True when this gallery's media must not be served from the static /uploads mount on public
    surfaces and has to go through the access-checked `/api/public/g/{token}/images/{id}/…` proxy
    instead. The single gate for `proxy_variants` in image_service — every public serializer and
    cover/hero URL builder must consult it so the rules can't drift:

    - **downloads disabled** — a static URL exposes `stored_filename`, from which a viewer derives
      the sibling `…/original/{sf}` path and bypasses the download gate;
    - **watermark active** — the static renditions are the clean ones;
    - **password-protected** — the static mount has no auth, so a once-seen URL (shared, cached,
      or logged) would open the photo without the password; the proxy re-checks the gallery JWT;
    - **expiring** — a static URL keeps working after `expires_at` (nginx caches it for 30 days);
      the proxy 410s with the gallery.
    """
    if not gallery.downloads_enabled:
        return True
    if gallery.password_hash or gallery.expires_at:
        return True
    return watermark_active(gallery)


def watermark_active(gallery: Gallery) -> bool:
    """Whether `gallery` has an active watermark (`watermark_service.is_active` on its settings)."""
    if not gallery.watermark_settings:
        return False
    try:
        return watermark_service.is_active(json.loads(gallery.watermark_settings))
    except Exception:
        return False


def originals_downloadable(gallery: Gallery) -> bool:
    """The single gate for handing a client the *clean original* of a still image: downloads on and
    no active watermark. Used by the per-photo `/original` proxy, every public ZIP path (stream,
    job, pre-flight, job download) and `downloadable_children` — a ZIP must never be a side door
    around a watermark the single-photo download refuses."""
    return bool(gallery.downloads_enabled) and not watermark_active(gallery)


def downloadable_children(db: Session, gallery: Gallery, share_tokens: set[str]) -> list[Gallery]:
    """The direct sub-galleries a public ZIP of `gallery` may bundle, restricted to the requested
    share tokens. A child's own protections apply: a password-protected child (its cover is hidden
    behind the gate in the nav too), one with downloads off or an active watermark
    (`originals_downloadable`), or an expired one is silently dropped —
    the parent's token must not become a skeleton key for the child's originals."""
    return [
        c for c in gallery_repo.get_children(db, gallery.id)
        if c.share_token in share_tokens
        and not c.password_hash
        and originals_downloadable(c)
        and not _is_expired(c)
    ]


def _effective_cover_url(
    gallery: Gallery, photo_cover, storage: StorageProvider, public: bool = False
) -> str | None:
    """Cover for the gallery card: an uploaded cover image wins; else the first/pinned photo.
    Public callers set `public=True` so a protected gallery's photo cover routes through the
    access-checked proxy (by image id) instead of leaking the static rendition URL."""
    uploaded = _uploaded_cover_url(gallery, public=public)
    if uploaded:
        return uploaded
    if photo_cover and photo_cover.processing_status == "done" and not photo_cover.is_video:
        if public and variants_protected(gallery):
            return proxy_media_url(gallery.share_token, photo_cover.id, photo_cover.stored_filename, "thumb")
        return storage.get_url(f"{gallery.id}/thumb/{photo_cover.stored_filename}")
    return None


def _hero_medium_url(gallery: Gallery, image_id: str, stored_filename: str,
                     watermark_enabled: bool, storage: StorageProvider) -> str:
    """Full-screen opener URL for a photo's `medium` rendition. Protected galleries (watermark,
    downloads off, password, expiry — see `variants_protected`) route through the access-checked
    public proxy (which composites the watermark) so an auto-header never leaks an un-watermarked
    or un-gated view."""
    if (watermark_enabled or variants_protected(gallery)) and gallery.share_token:
        return proxy_media_url(gallery.share_token, image_id, stored_filename, "medium")
    return storage.get_url(f"{gallery.id}/medium/{stored_filename}")


def _auto_header_fallback_url(db: Session, gallery: Gallery, cover, image_count: int,
                              watermark_enabled: bool, storage: StorageProvider) -> str | None:
    """Opt-in auto-header: a *stable* non-cover photo for the opener when none is set manually.

    Returns None unless `auto_header_enabled` is on, the gallery has no manual header, and it has its
    own photos (containers → None). The pick is seeded on the gallery id so it stays constant across
    requests (an unstable header would churn the OG link preview and read as a bug) yet varies across
    galleries, and it avoids the cover so the banner and the card differ. Callers gate on the
    instance `auto_header_enabled` flag. See docs/proposals/auto-header-image.md."""
    if _header_image_url(gallery) or image_count <= 0:
        return None
    candidates = gallery_repo.get_auto_header_candidates(db, gallery.id)
    if not candidates:
        return None
    pool = candidates
    if cover is not None and len(candidates) >= 2:
        pool = [c for c in candidates if c[0] != cover.id] or candidates
    seed = int(hashlib.sha1(gallery.id.encode()).hexdigest(), 16)
    image_id, stored_filename = pool[seed % len(pool)]
    return _hero_medium_url(gallery, image_id, stored_filename, watermark_enabled, storage)


def _build_response(
    gallery: Gallery,
    db: Session,
    storage: StorageProvider,
    image_counts: dict[str, int] | None = None,
    cover_images: dict[str, object] | None = None,
    comment_counts: dict[str, int] | None = None,
    include_auto_header: bool = False,
    last_activity: dict[str, datetime] | None = None,
    reviewed_count: int | None = None,
) -> GalleryResponse:
    image_count = image_counts.get(gallery.id, 0) if image_counts is not None else gallery_repo.count_images(db, gallery.id)
    cover = cover_images.get(gallery.id) if cover_images is not None else gallery_repo.get_cover_image(db, gallery)
    cover_url = _effective_cover_url(gallery, cover, storage)
    gallery_comment_count = comment_counts.get(gallery.id, 0) if comment_counts is not None else comment_repo.count_by_gallery(db, gallery.id)
    # Off by default: the auto-header pick costs a query per gallery, which the tree list can't
    # afford. Only the detail endpoint (one gallery) opts in, so the admin sees the same banner
    # the client gets. Watermarks are off — admin views are never watermarked (see image_service).
    fallback_url = None
    if include_auto_header and settings_repo.get(db).auto_header_enabled:
        fallback_url = _auto_header_fallback_url(db, gallery, cover, image_count, False, storage)
    return GalleryResponse.model_validate({
        **gallery.__dict__,
        "image_count": image_count,
        "comment_count": gallery_comment_count,
        "cover_image_url": cover_url,
        "header_image_url": _header_image_url(gallery),
        "header_image_fallback_url": fallback_url,
        "last_client_activity_at": (
            last_activity.get(gallery.id) if last_activity is not None
            else gallery_repo.batch_last_client_activity(db, [gallery.id]).get(gallery.id)
        ),
        "reviewed_count": reviewed_count,
        "children": [],
    })


def _build_tree(
    galleries: list[Gallery],
    db: Session,
    storage: StorageProvider,
    parent_id: str | None = None,
    image_counts: dict[str, int] | None = None,
    cover_images: dict[str, object] | None = None,
    comment_counts: dict[str, int] | None = None,
    last_activity: dict[str, datetime] | None = None,
) -> list[GalleryResponse]:
    result = []
    for g in galleries:
        if g.parent_id == parent_id:
            node = _build_response(g, db, storage, image_counts, cover_images, comment_counts,
                                   last_activity=last_activity)
            node.children = _build_tree(galleries, db, storage, parent_id=g.id,
                                        image_counts=image_counts, cover_images=cover_images,
                                        comment_counts=comment_counts, last_activity=last_activity)
            result.append(node)
    return result


def list_gallery_tree(db: Session, storage: StorageProvider) -> list[GalleryResponse]:
    galleries = gallery_repo.get_all_active(db)
    ids = [g.id for g in galleries]
    image_counts = gallery_repo.batch_image_counts(db, ids)
    cover_images = gallery_repo.batch_cover_images(db, galleries)
    comment_counts = gallery_repo.batch_comment_counts(db, ids)
    last_activity = gallery_repo.batch_last_client_activity(db, ids)
    return _build_tree(galleries, db, storage,
                       image_counts=image_counts, cover_images=cover_images,
                       comment_counts=comment_counts, last_activity=last_activity)


def get_gallery(db: Session, gallery_id: str, storage: StorageProvider) -> GalleryResponse:
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    reviewed = analytics_repo.review_status(db, gallery.id)["reviewed"]
    return _build_response(gallery, db, storage, include_auto_header=True, reviewed_count=reviewed)


def mark_gallery_seen(db: Session, gallery_id: str) -> None:
    """The photographer opened this gallery: client activity up to now is no longer "new"."""
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    gallery_repo.mark_seen(db, gallery)


def create_gallery(db: Session, data: GalleryCreate, storage: StorageProvider) -> GalleryResponse:
    # "" means top-level, same as null — an API client that serialises an unset parent as an empty
    # string must not hit the FK constraint (a 500) on a row with parent_id="".
    parent_id = data.parent_id or None
    parent = None
    if parent_id:
        parent = gallery_repo.get_by_id(db, parent_id)
        if not parent:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Parent gallery not found")

    now = datetime.now(timezone.utc)
    kwargs = dict(
        id=str(uuid.uuid4()),
        parent_id=parent_id,
        name=data.name,
        description=data.description,
        password_hash=hash_password(data.password) if data.password else None,
        share_token=_random_token(db),
        mode=data.mode,
        layout=data.layout,
        sort_order=data.sort_order,
        downloads_enabled=data.downloads_enabled,
        enable_team_voting=data.enable_team_voting,
        headline=data.headline,
        expires_at=data.expires_at,
        created_at=now,
        updated_at=now,
    )
    # Parent / mode-preset values win over GalleryCreate's schema defaults; fields the
    # request set explicitly are never in the resolved dict.
    kwargs.update(_resolve_create_defaults(db, data, parent))
    gallery = gallery_repo.create(db, **kwargs)
    # Gallery-list changes go to the admin-wide room: a new gallery has no room of its own yet, and
    # the overview / nav tree (which watch no particular gallery) must learn about out-of-band
    # creates — an API-token client (Lightroom, a desktop uploader) never touches the browser's cache.
    realtime_publish_admin("gallery", gallery.id)
    return _build_response(gallery, db, storage)


def derive_gallery(
    db: Session, source_gallery_id: str, data: GalleryDerive, storage: StorageProvider
) -> GalleryResponse:
    """Create a new gallery from a set of a gallery's images. The new gallery is a sub-gallery of
    the source (parent_id == source) or top-level (parent_id is None), and inherits the source's
    mode. Images are copied or moved into it."""
    from app.services import image_service  # local import avoids a service import cycle

    source = gallery_repo.get_by_id(db, source_gallery_id)
    if not source:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    if data.parent_id and not gallery_repo.get_by_id(db, data.parent_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Parent gallery not found")

    # Pre-validate the images (some belong to the source, and their files are there), so we never
    # create an empty gallery and then fail (the bulk transfer re-checks and orders).
    live = {img.id: img for img in image_repo.get_by_gallery(db, source_gallery_id)}
    seen: set[str] = set()
    valid = [i for i in data.image_ids if i in live and not (i in seen or seen.add(i))]
    if not valid:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No valid images for the new gallery")
    image_service.require_originals([live[i] for i in valid], storage)

    new = create_gallery(
        db, GalleryCreate(name=data.name, parent_id=data.parent_id, mode=source.mode), storage
    )
    image_service.transfer_images(
        db,
        image_ids=valid,
        source_gallery_id=source_gallery_id,
        target_gallery_id=new.id,
        operation=data.operation,
        storage=storage,
    )
    try:
        activity_repo.log(
            db, source_gallery_id, "derived", "Admin",
            meta={"name": data.name, "count": len(valid), "operation": data.operation},
        )
    except Exception:
        pass
    return get_gallery(db, new.id, storage)


def update_gallery(
    db: Session, gallery_id: str, data: GalleryUpdate, storage: StorageProvider
) -> GalleryResponse:
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")

    updates: dict = {}
    if data.name is not None:
        updates["name"] = data.name
    if data.description is not None:
        updates["description"] = data.description
    if data.watermark_settings is not None:
        try:
            normalized = WatermarkSettings.model_validate(json.loads(data.watermark_settings))
        except Exception:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid watermark settings")
        updates["watermark_settings"] = normalized.model_dump_json()
        # The composited cache is keyed per settings-hash — superseded hashes would linger on disk
        # forever. It's pure cache, so drop it wholesale whenever the settings change.
        watermark_service.purge_gallery_cache(gallery.id)
    if data.headline is not None:
        updates["headline"] = data.headline or None  # "" → None

    # Plain pass-through fields where None means "no change".
    for field in _PASSTHROUGH_UPDATE_FIELDS:
        value = getattr(data, field)
        if value is not None:
            updates[field] = value

    # `pinned` is handled separately (not in _PASSTHROUGH_UPDATE_FIELDS): it must never cascade to
    # sub-galleries or be inherited on create, since that set seeds _CASCADE_FIELDS.
    if data.pinned is not None:
        updates["pinned"] = data.pinned

    # `notifications_enabled` is operational (like pinned): never cascades, never inherited.
    if data.notifications_enabled is not None:
        updates["notifications_enabled"] = data.notifications_enabled

    # expires_at: None in payload = clear; omitted = no change
    if "expires_at" in data.model_fields_set:
        updates["expires_at"] = data.expires_at

    # bg_dimmed_color: explicit field set = apply (None clears it)
    if "bg_dimmed_color" in data.model_fields_set:
        updates["bg_dimmed_color"] = data.bg_dimmed_color

    # subgallery_presets: explicit field set = apply (already normalized by the schema validator);
    # explicit null clears. Only affects NEW sub-galleries; cascaded so descendants share templates.
    if "subgallery_presets" in data.model_fields_set:
        updates["subgallery_presets"] = data.subgallery_presets

    # cover_image_id: explicit field set = apply (None clears, UUID pins). Pinning a photo as cover
    # also drops any uploaded cover so the chosen photo wins (uploaded cover otherwise takes precedence).
    if "cover_image_id" in data.model_fields_set:
        updates["cover_image_id"] = data.cover_image_id or None
        if data.cover_image_id:
            pinned = image_repo.get_by_id(db, data.cover_image_id)
            if not pinned or pinned.gallery_id != gallery_id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cover image is not in this gallery")
            updates["cover_image_filename"] = None

    # header focus point: update when explicitly provided
    if data.header_focus_x is not None:
        updates["header_focus_x"] = data.header_focus_x
    if data.header_focus_y is not None:
        updates["header_focus_y"] = data.header_focus_y

    # password="" removes password, password=None means no change, non-empty sets new password
    if data.password is not None:
        updates["password_hash"] = hash_password(data.password) if data.password else None

    if updates:
        gallery = gallery_repo.update(db, gallery, **updates)

        # Cascade presentation/collaboration settings to the whole subtree when requested —
        # every descendant, not just direct children (galleries nest to any depth).
        # Identity fields (name/password/headline/watermark) are never cascaded.
        if data.apply_to_subgalleries:
            cascade = {k: v for k, v in updates.items() if k in _CASCADE_FIELDS}
            # subgallery_presets isn't a look & behaviour field of the child itself (it's a template
            # for the child's own sub-galleries), so it's not in _CASCADE_FIELDS — cascade it too so
            # editing a container's templates pushes them across the whole subtree.
            if "subgallery_presets" in updates:
                cascade["subgallery_presets"] = updates["subgallery_presets"]
            if cascade:
                descendant_ids = [c.id for c in gallery_repo.get_descendants(db, gallery.id)]
                gallery_repo.bulk_update(db, descendant_ids, **cascade)

        realtime_publish_admin("gallery", gallery.id)

    return _build_response(gallery, db, storage)


def move_gallery(
    db: Session, gallery_id: str, target_parent_id: str | None, storage: StorageProvider
) -> GalleryResponse:
    """Reparent a gallery: nest it under any gallery, or move it to the top level.

    Galleries nest to any depth; the only constraints are that the target isn't the gallery itself
    or one of its descendants (which would create a cycle).
    """
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")

    if target_parent_id == gallery_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="A gallery can't be moved into itself")

    if target_parent_id is not None:
        target = gallery_repo.get_by_id(db, target_parent_id)
        if not target:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target gallery not found")
        # Walk up from the target; the gallery being moved must not be one of its ancestors.
        node = target
        while node is not None:
            if node.id == gallery_id:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Can't move a gallery into its own sub-gallery",
                )
            node = gallery_repo.get_by_id(db, node.parent_id) if node.parent_id else None

    if gallery.parent_id == target_parent_id:
        return _build_response(gallery, db, storage)

    # Append at the destination level.
    if target_parent_id is None:
        siblings = [g for g in gallery_repo.get_all_active(db) if g.parent_id is None and g.id != gallery_id]
    else:
        siblings = [g for g in gallery_repo.get_children(db, target_parent_id) if g.id != gallery_id]
    gallery = gallery_repo.update(db, gallery, parent_id=target_parent_id, sort_order=len(siblings))
    realtime_publish_admin("gallery", gallery.id)
    return _build_response(gallery, db, storage)


def _slugify(text: str) -> str:
    """Lowercase, non-alphanumerics → hyphens, collapse repeats, trim, cap at 80 chars."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80].strip("-")
    return slug or "gallery"


def _unique_slug(db: Session, base: str, exclude_id: str) -> str:
    """Return `base`, or `base-2`, `base-3`, … until it's free."""
    if not gallery_repo.share_token_exists(db, base, exclude_id):
        return base
    n = 2
    while True:
        candidate = f"{base[:76]}-{n}"
        if not gallery_repo.share_token_exists(db, candidate, exclude_id):
            return candidate
        n += 1


def set_share_token(
    db: Session, gallery_id: str, strategy: str, value: str | None, storage: StorageProvider
) -> GalleryResponse:
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")

    if strategy == "named":
        token = _unique_slug(db, _slugify(gallery.name), gallery.id)
    elif strategy == "random":
        token = _random_token(db, gallery.id)
    elif strategy == "custom":
        token = (value or "").strip().lower()
        if not _SLUG_RE.match(token):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Link must be 3–80 characters: lowercase letters, numbers and hyphens.",
            )
        if gallery_repo.share_token_exists(db, token, gallery.id):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="That link is already taken.")
    else:  # unreachable given the schema Literal, but keep it explicit
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown strategy")

    gallery = gallery_repo.update(db, gallery, share_token=token)
    realtime_publish_admin("gallery", gallery.id)
    return _build_response(gallery, db, storage)


def delete_gallery(db: Session, gallery_id: str) -> None:
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    gallery_repo.soft_delete(db, gallery)
    trash_task.submit_sweep()
    realtime_publish_admin("gallery", gallery_id)


def empty_gallery(db: Session, gallery_id: str) -> None:
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    gallery_repo.empty(db, gallery)
    trash_task.submit_sweep()
    # Emptying soft-deletes the whole descendant subtree, so the tree changes too.
    realtime_publish_admin("gallery", gallery_id)


def resolve_public_gallery(db: Session, share_token: str) -> Gallery:
    """The live gallery behind a share token — 404 when unknown, 410 when expired. One query.

    Every public endpoint that only needs the gallery row (media proxy, flag/rate/like/vote,
    comments, …) goes through this, not `get_public_gallery`: that one builds the full public
    payload (counts, covers, children, breadcrumbs — ~10-15 queries) and would run per thumbnail.
    The caller still runs the password check (`_require_gallery_access`)."""
    gallery = gallery_repo.get_by_share_token(db, share_token)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    if _is_expired(gallery):
        raise CodedHTTPException(
            status_code=status.HTTP_410_GONE,
            code="gallery_expired",
            detail="This gallery has expired",
        )
    return gallery


def get_public_gallery(
    db: Session, share_token: str, storage: StorageProvider
) -> tuple[Gallery, GalleryPublicResponse]:
    gallery = resolve_public_gallery(db, share_token)

    # Public view: pending (unapproved) client uploads are invisible and don't count — so a gallery
    # whose only photos are pending reads as empty (container/content gate stays correct).
    image_count = gallery_repo.count_images(db, gallery.id, only_approved=True)
    cover = gallery_repo.get_cover_image(db, gallery, only_approved=True)
    cover_url = _effective_cover_url(gallery, cover, storage, public=True)

    watermark_enabled = watermark_active(gallery)

    # Build navigation data: direct sub-galleries and parent info. Expired children would only
    # 410 when opened — don't list them.
    raw_children = [c for c in gallery_repo.get_children(db, gallery.id) if not _is_expired(c)]
    child_ids = [c.id for c in raw_children]
    child_counts = gallery_repo.batch_image_counts(db, child_ids, only_approved=True) if child_ids else {}
    child_covers = gallery_repo.batch_cover_images(db, raw_children, only_approved=True) if raw_children else {}
    subgalleries = []
    for c in raw_children:
        # Locally scoped so they don't clobber the gallery's own cover_url computed above.
        # A password-protected child keeps its cover behind the gate (same policy as the OG image).
        child_cover_url = (
            None if c.password_hash
            else _effective_cover_url(c, child_covers.get(c.id), storage, public=True)
        )
        subgalleries.append(SubGalleryNavItem(
            name=c.name,
            share_token=c.share_token,
            image_count=child_counts.get(c.id, 0),
            cover_image_url=child_cover_url,
        ))
    parent_name: str | None = None
    parent_share_token: str | None = None
    parent_mode: str | None = None
    parent_cover_image_url: str | None = None
    ancestors: list[dict] = []
    # "Standalone access" makes a gallery a navigation boundary: clients can't see its parent or
    # ancestors (so a shared sub-gallery never reveals the parent container or its siblings).
    if gallery.parent_id and not gallery.hide_parent_nav:
        parent = gallery_repo.get_by_id(db, gallery.parent_id)
        if parent:
            parent_name = parent.name
            parent_share_token = parent.share_token
            parent_mode = parent.mode
            if not parent.password_hash:
                parent_cover = gallery_repo.get_cover_image(db, parent, only_approved=True)
                parent_cover_image_url = _effective_cover_url(parent, parent_cover, storage, public=True)
        # Walk up for the breadcrumb, stopping (inclusive) at the first standalone ancestor so the
        # chain is clamped to the visible subtree.
        node = parent
        while node is not None:
            ancestors.insert(0, {"name": node.name, "share_token": node.share_token})
            if node.hide_parent_nav:
                break
            node = gallery_repo.get_by_id(db, node.parent_id) if node.parent_id else None

    app_settings = settings_repo.get(db)
    public = GalleryPublicResponse.model_validate({
        **gallery.__dict__,
        "image_count": image_count,
        "cover_image_url": cover_url,
        "watermark_enabled": watermark_enabled,
        "high_res_previews": app_settings.high_res_previews,
        "lightbox_backdrop": app_settings.lightbox_backdrop,
        "lightbox_zoom_enabled": app_settings.lightbox_zoom_enabled,
        "lightbox_zoom_max": app_settings.lightbox_zoom_max,
        "rating_mode": app_settings.rating_mode,
        "flag_labels": app_settings.flag_labels,
        "flag_legend_enabled": app_settings.flag_legend_enabled,
        "default_sort": app_settings.gallery_sort,
        "default_sort_dir": app_settings.gallery_sort_dir,
        "header_image_url": _header_image_url(gallery, public=True),
        "header_image_fallback_url": (
            _auto_header_fallback_url(db, gallery, cover, image_count, watermark_enabled, storage)
            if app_settings.auto_header_enabled else None
        ),
        "subgalleries": subgalleries,
        "parent_name": parent_name,
        "parent_share_token": parent_share_token,
        "parent_mode": parent_mode,
        "parent_cover_image_url": parent_cover_image_url,
        "ancestors": ancestors,
        "accent_color": app_settings.accent_color,
        # Global branding footer — only surfaced when enabled.
        "footer": app_settings.footer if app_settings.footer_enabled else None,
        # Always-on legal strip. Deliberately NOT gated by footer_enabled: an Impressum must be
        # reachable from every page, and the AGPL §13 source offer is not an opt-out.
        "source_url": app_settings.source_url,
        "support_link_enabled": app_settings.support_link_enabled,
        "impressum_available": bool((app_settings.impressum or "").strip()),
        "privacy_available": bool((app_settings.privacy or "").strip()),
        # Studio identity for the client gallery header.
        "instance_name": app_settings.instance_name,
        "logo_url": f"/branding/{app_settings.logo_filename}" if app_settings.logo_filename else None,
    })
    return gallery, public


@dataclass(frozen=True)
class PreviewImage:
    """The picture behind a share link's preview card, before it is scaled down."""

    gallery_id: str
    path: str
    etag: str
    # (image id, settings) when the source is a photo of a watermarked gallery: the preview must
    # carry the mark too, never a clean 1200 px copy of what the gallery only shows marked.
    watermark: tuple[str, dict] | None = None


def _preview_image(gallery: Gallery, db: Session) -> PreviewImage | None:
    """Source of the link preview: header → uploaded cover → first photo (medium).

    Decided without looking at the media volume. That may be a disk that went to sleep and needs ten
    seconds to spin up, and `/meta` holds back the whole gallery page until it answers. A photo's
    row (`done`) and file name (new on every upload and Replace) are enough to know what to show."""
    photo_id = None
    watermark = None
    if gallery.header_image_filename or gallery.cover_image_filename:
        kind = "header" if gallery.header_image_filename else "cover"
        subdir, attr = _BRANDING_KINDS[kind]
        path = os.path.join(app_config.branding_dir, subdir, gallery.id, getattr(gallery, attr))
        if not os.path.exists(path):
            return None
    else:
        photo = gallery_repo.get_cover_image(db, gallery, only_approved=True)
        if not photo or photo.processing_status != "done" or photo.is_video:
            return None
        photo_id = photo.id
        path = os.path.join(app_config.upload_dir, gallery.id, "medium", photo.stored_filename)
        if watermark_active(gallery):
            watermark = (photo.id, json.loads(gallery.watermark_settings))
    # The og:image is *derived* from this (bounded small) rather than serving it raw — a multi-MB
    # header otherwise breaks WhatsApp's link preview.
    sig = "|".join([
        path, photo_id or "", gallery.watermark_settings if watermark else "",
        str(app_config.og_image_max_px), str(app_config.og_image_quality),
    ])
    return PreviewImage(gallery.id, path, hashlib.sha1(sig.encode()).hexdigest()[:16], watermark)


def get_og_image_source(db: Session, share_token: str) -> PreviewImage | None:
    """The preview image of a share link, or None when there is none to show: unknown/expired token,
    password-protected gallery, or no picture yet. Database only, so a conditional 304 is free."""
    gallery = gallery_repo.get_by_share_token(db, share_token)
    if not gallery or _is_expired(gallery) or gallery.password_hash is not None:
        return None
    return _preview_image(gallery, db)


def render_og_image(source: PreviewImage) -> bytes | None:
    """Bounded JPEG for the link preview (≤ og_image_max_px), or None when the source file is gone
    or can't be watermarked. Cached on the data volume (storage/og_cache.py), so it survives restarts
    and a repeat unfurl needs neither the media disk nor Pillow, which is imported lazily to keep the
    pipeline out of modules that only need gallery CRUD."""
    cached = og_cache.read(source.gallery_id, source.etag)
    if cached is not None:
        return cached
    from app.tasks.image_processing import resize_bytes

    path = source.path
    try:
        if source.watermark:
            image_id, ws = source.watermark
            path, _etag = watermark_service.composited_variant(
                source.gallery_id, image_id, "medium", path, ws, media_version(os.path.basename(path)),
            )
        with open(path, "rb") as f:
            raw = f.read()
    except (FileNotFoundError, watermark_service.WatermarkUnavailable):
        return None
    data = resize_bytes(raw, app_config.og_image_max_px, app_config.og_image_quality)
    og_cache.write(source.gallery_id, source.etag, data)
    return data


def _absolutize(rel: str | None, base: str | None) -> str | None:
    """Make an app-relative URL absolute against ``public_base_url`` when it's set; otherwise leave
    it relative for the frontend to resolve via Next's ``metadataBase``."""
    if not rel or rel.startswith(("http://", "https://")) or not base:
        return rel
    return base.rstrip("/") + rel


def get_gallery_meta(db: Session, share_token: str) -> GalleryMetaResponse:
    """Side-effect-free preview metadata for a share link (Open Graph / link unfurls).

    Unlike ``get_public_gallery`` this enqueues NO view notification and logs NO activity — a
    scraper fetching the link must not look like a client opening the gallery. Expired/unknown
    tokens 404 so the frontend falls back to the generic preview. Password-protected galleries
    expose their name but not the cover image."""
    gallery = gallery_repo.get_by_share_token(db, share_token)
    if not gallery or _is_expired(gallery):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")

    app_settings = settings_repo.get(db)
    password_protected = gallery.password_hash is not None
    image_url = None
    if not password_protected and _preview_image(gallery, db):
        # Point at the bounded og:image endpoint (not the raw header/cover), so WhatsApp's strict
        # image-size cap is always satisfied. See docs/architecture/.
        image_url = _absolutize(
            f"/api/public/g/{share_token}/og-image", app_settings.public_base_url
        )

    return GalleryMetaResponse(
        name=gallery.name,
        description=gallery.description or "",
        image_url=image_url,
        instance_name=app_settings.instance_name,
        password_protected=password_protected,
    )


def export_flagged(db: Session, gallery_id: str, flag: str | None = None, include_flag: bool = False) -> str:
    """Generate a plain-text export of flagged image filenames."""
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")

    images = gallery_repo.get_flagged_images(db, gallery_id, flag=flag)
    lines = []
    for img in images:
        # Older rows may carry a folder path in original_filename (folder uploads); keep only the base.
        name = os.path.basename(img.original_filename)
        if include_flag:
            lines.append(f"{img.color_flag},{name}")
        else:
            lines.append(name)
    return "\n".join(lines)


# --- Branding images (header / cover) ------------------------------------------------------------

_BRANDING_KINDS = {
    "header": ("gallery-headers", "header_image_filename"),
    "cover": ("gallery-covers", "cover_image_filename"),
}


def store_branding_image(db: Session, gallery_id: str, data: bytes, kind: str) -> Gallery:
    """Store an uploaded header/cover as a bounded JPEG under branding/, replacing the previous one.
    The pixels are re-encoded (EXIF stripped, size capped — a 4 MB+ original must not become the
    page banner or the og:image) *before* anything on disk changes, so a corrupt upload leaves the
    working image in place. A cover upload also drops a pinned photo cover: the upload wins."""
    from app.tasks.image_processing import resize_bytes

    subdir, attr = _BRANDING_KINDS[kind]
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    try:
        data = resize_bytes(data, app_config.header_max_px, app_config.header_quality)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Could not process image")

    target_dir = os.path.join(app_config.branding_dir, subdir, gallery_id)
    os.makedirs(target_dir, exist_ok=True)
    filename = f"{uuid.uuid4()}.jpg"
    with open(os.path.join(target_dir, filename), "wb") as f:
        f.write(data)
    previous = getattr(gallery, attr)
    if previous:
        old = os.path.join(target_dir, previous)
        if os.path.exists(old):
            os.unlink(old)
    updates = {attr: filename}
    if kind == "cover":
        updates["cover_image_id"] = None
    gallery = gallery_repo.update(db, gallery, **updates)
    realtime_publish_admin("gallery", gallery.id)
    return gallery


def remove_branding_image(db: Session, gallery_id: str, kind: str) -> None:
    subdir, attr = _BRANDING_KINDS[kind]
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    current = getattr(gallery, attr)
    if not current:
        return
    old = os.path.join(app_config.branding_dir, subdir, gallery_id, current)
    if os.path.exists(old):
        os.unlink(old)
    gallery_repo.update(db, gallery, **{attr: None})
    realtime_publish_admin("gallery", gallery.id)


# --- Watermark image file --------------------------------------------------------------------------

def _watermark_settings_dict(gallery: Gallery) -> dict:
    if not gallery.watermark_settings:
        return {}
    try:
        return json.loads(gallery.watermark_settings)
    except Exception:
        return {}


def set_watermark_file(db: Session, gallery_id: str, data: bytes, ext: str, storage: StorageProvider) -> str:
    """Store an uploaded watermark image for the gallery and point its settings at it; the previous
    file (if any) is removed so re-uploads don't pile up orphans."""
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    ws = _watermark_settings_dict(gallery)
    previous = ws.get("filename")
    filename = watermark_service.save_watermark(gallery_id, data, ext)
    ws["filename"] = filename
    update_gallery(db, gallery_id, GalleryUpdate.model_validate({"watermark_settings": json.dumps(ws)}), storage)
    if previous and previous != filename:
        watermark_service.delete_watermark(gallery_id, previous)
    return filename


def clear_watermark_file(db: Session, gallery_id: str, storage: StorageProvider) -> None:
    gallery = gallery_repo.get_by_id(db, gallery_id)
    if not gallery:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Gallery not found")
    ws = _watermark_settings_dict(gallery)
    if not ws.get("filename"):
        return
    watermark_service.delete_watermark(gallery_id, ws["filename"])
    ws["filename"] = None
    update_gallery(db, gallery_id, GalleryUpdate.model_validate({"watermark_settings": json.dumps(ws)}), storage)


# --- Public ZIP composition ------------------------------------------------------------------------

def nothing_to_download() -> CodedHTTPException:
    return CodedHTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        code="nothing_to_download",
        detail="Nothing to download in the current selection",
    )


def public_zip_selection(
    db: Session, gallery: Gallery, image_ids: set[str] | None, sub_tokens: set[str]
) -> ZipSelection:
    """What a visitor really gets of what they asked for: photos this gallery shows them, or the
    whole gallery with the sub-galleries they could open on their own. 400 when nothing is left.
    Database only, so asking doesn't wait for a sleeping media disk."""
    if image_ids is not None:
        shown = {img.id for img in image_repo.get_by_gallery(db, gallery.id, only_approved=True)}
        if not image_ids & shown:
            raise nothing_to_download()
        return ZipSelection(gallery.id, image_ids=frozenset(image_ids & shown))
    _entries, total = public_zip_entries(db, gallery, sub_tokens)
    if total == 0:
        raise nothing_to_download()
    children = downloadable_children(db, gallery, sub_tokens)
    return ZipSelection(gallery.id, sub_tokens=frozenset(c.share_token for c in children))


def public_zip_members(db: Session, gallery: Gallery, selection: ZipSelection) -> list[tuple[str, str]]:
    """`(path, name in the archive)` of every file in a public ZIP. Decides everything afresh: a
    remembered selection may be hours old and must not outlive a deletion or a changed setting."""
    from app.tasks.zip_task import collect_members

    if selection.image_ids is not None:
        members = collect_members(
            db, [(gallery.id, "")], only_approved=True, image_ids=set(selection.image_ids)
        )
    else:
        entries, _total = public_zip_entries(db, gallery, set(selection.sub_tokens))
        members = collect_members(db, entries, only_approved=True)
    if not members:
        raise nothing_to_download()
    return members


def public_zip_entries(db: Session, gallery: Gallery, sub_tokens: set[str]) -> tuple[list[tuple[str, str]], int]:
    """(gallery_id, folder) entries for a public "download all (+ selected sub-galleries)" ZIP, and
    the number of approved images they hold. With no sub-galleries selected the archive is flat;
    otherwise each gallery's images go into a folder named after it. Pending client uploads never
    count and never enter a public download; a child's own gates apply (`downloadable_children`)."""
    from app.tasks.zip_task import safe_folder

    selected = downloadable_children(db, gallery, sub_tokens)
    counts = gallery_repo.batch_image_counts(db, [gallery.id] + [c.id for c in selected], only_approved=True)
    entries: list[tuple[str, str]] = []
    if not selected:
        entries.append((gallery.id, ""))
    else:
        if counts.get(gallery.id, 0) > 0:
            entries.append((gallery.id, safe_folder(gallery.name)))
        entries.extend((c.id, safe_folder(c.name)) for c in selected)
    total = sum(counts.get(gid, 0) for gid, _ in entries)
    return entries, total
