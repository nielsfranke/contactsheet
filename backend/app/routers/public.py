# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

import json
import mimetypes
import os
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session

from app import zip_selection
from app.auth.dependencies import GalleryAccess, gallery_id_from_token_value, get_optional_admin, get_optional_gallery_token
from app.auth.jwt import create_gallery_token
from app.auth.password import verify_password
from app.config import settings as app_settings
from app.database import get_db
from app.errors import CodedHTTPException
from app.dependencies import get_storage
from app.rate_limit import limiter
from app.realtime import publish as realtime_publish
from app.repositories import activity_repo, comment_repo, gallery_repo, image_repo, like_repo, settings_repo, vote_repo
from app.schemas.auth import GalleryAuthRequest, GalleryAuthResponse
from app.schemas.collection import CollectionCreate, CollectionResponse, CollectionUpdate
from app.schemas.comment import CommentCreate, CommentResponse
from app.schemas.gallery import GalleryMetaResponse
from app.schemas.image import ImageResponse, PublicFlagRequest, PublicLikeRequest, PublicRateRequest, UploadResponse
from app.schemas.settings import LegalPageResponse
from app.schemas.vote import VoteCreate, VoteResponse
from app.schemas.zip_job import PublicZipRequest, PublicZipSelection
from app.services import activity_service, collection_service, comment_service, gallery_service, image_service, notification_service, watermark_service
from app.storage.base import StorageProvider
from app.tasks.zip_task import open_zip_stream, safe_folder
from app.utils import attachment_disposition

router = APIRouter(prefix="/api/public", tags=["public"])


def _has_access(gallery, access: GalleryAccess | None) -> bool:
    """A password-protected gallery needs a token for *this* gallery issued against its *current*
    password (changing the password invalidates outstanding tokens)."""
    return not gallery.password_hash or (access is not None and access.unlocks(gallery))


def _require_gallery_access(gallery, gallery_id_from_token: GalleryAccess | None):
    """Raise 401 if gallery is password-protected and the token doesn't unlock it."""
    if not _has_access(gallery, gallery_id_from_token):
        raise CodedHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="gallery_token_required",
            detail="Gallery access token required",
        )


@router.get("/legal/{doc}", response_model=LegalPageResponse)
def get_legal_page(doc: Literal["impressum", "privacy"], db: Session = Depends(get_db)):
    """Public legal page body (Impressum / privacy policy). Unauthenticated by design — these must
    be reachable from every public page, so they are gated by neither a share token nor
    `footer_enabled`.

    Side-effect-free, like `/g/{share_token}/meta`: no activity row, no notification. An unset (or
    whitespace-only) page returns 404 so the frontend route and its footer link stay absent rather
    than rendering an empty page.

    The body is returned as plain text and is rendered as text by the client — never as HTML.
    """
    content = (getattr(settings_repo.get(db), doc) or "").strip()
    if not content:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Page not set")
    return LegalPageResponse(doc=doc, content=content)


@router.get("/g/{share_token}")
def get_public_gallery(
    request: Request,
    share_token: str,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
    is_admin: bool = Depends(get_optional_admin),
):
    gallery, public_response = gallery_service.get_public_gallery(db, share_token, storage)

    if not _has_access(gallery, gallery_id_from_token):
        return {"requires_password": True}

    # Notify + log the share-link open (skip the photographer's own preview). The activity row is
    # deduped per IP and only written when IP logging is enabled.
    if not is_admin:
        notification_service.enqueue(db, gallery.id, "view")
        activity_service.log_view(db, gallery.id, request)

    return public_response


@router.get("/g/{share_token}/meta", response_model=GalleryMetaResponse)
def get_public_gallery_meta(share_token: str, db: Session = Depends(get_db)):
    """Open Graph preview metadata for a share link. Read-only and side-effect-free: a link-unfurl
    by a chat app must not enqueue a view notification or log an activity."""
    return gallery_service.get_gallery_meta(db, share_token)


_OG_CACHE_CONTROL = "public, max-age=300, must-revalidate"


@router.get("/g/{share_token}/og-image")
def get_public_gallery_og_image(share_token: str, request: Request, db: Session = Depends(get_db)) -> Response:
    """Bounded Open Graph preview image for a share link, derived on the fly from the gallery's
    header/cover/first photo (never the raw multi-MB original, which breaks WhatsApp's preview).
    Side-effect-free, ETag-cached. 404s for unknown/expired/password-protected galleries so the
    unfurl falls back to the generic preview."""
    source = gallery_service.get_og_image_source(db, share_token)
    if source is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No preview image")
    etag = f'"{source.etag}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": _OG_CACHE_CONTROL})
    data = gallery_service.render_og_image(source)
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No preview image")
    return Response(
        content=data,
        media_type="image/jpeg",
        headers={"ETag": etag, "Cache-Control": _OG_CACHE_CONTROL},
    )


@router.post("/g/{share_token}/auth", response_model=GalleryAuthResponse)
@limiter.limit("20/minute")
def auth_gallery(
    request: Request,
    share_token: str,
    body: GalleryAuthRequest,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)

    if not gallery.password_hash:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Gallery has no password")

    if not verify_password(body.password, gallery.password_hash):
        raise CodedHTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            code="gallery_password_invalid",
            detail="Wrong password",
        )

    token = create_gallery_token(gallery.id, gallery.password_hash)
    return GalleryAuthResponse(access_token=token)


@router.get("/g/{share_token}/images", response_model=list[ImageResponse])
def get_public_images(
    share_token: str,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)

    return image_service.list_public_images(db, gallery, storage, gallery_service.watermark_active(gallery))


@router.post("/g/{share_token}/images", response_model=list[UploadResponse], status_code=201)
@limiter.limit("10/minute")
def client_upload_images(
    request: Request,
    share_token: str,
    files: list[UploadFile] = File(...),
    uploader: str = Form(""),
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)
    ip = activity_service.resolve_ip(db, request)
    return image_service.client_upload_images(db, gallery, files, uploader, storage, ip=ip)


def _require_collections(gallery):
    # `sets_enabled` cascades to sub-galleries while `mode` does not — a Showcase child of a Review
    # container carries the toggle, so review_active (Review mode, or the client mode switch) is the
    # gate that actually decides whether clients may write here.
    if not gallery.sets_enabled or not gallery_service.review_active(gallery):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Collections are not enabled for this gallery")


@router.get("/g/{share_token}/collections", response_model=list[CollectionResponse])
def list_public_collections(
    share_token: str,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)
    _require_collections(gallery)
    return collection_service.list_collections(db, gallery.id, storage, public_gallery=gallery)


@router.post("/g/{share_token}/collections", response_model=CollectionResponse, status_code=201)
@limiter.limit("20/minute")
def create_public_collection(
    request: Request,
    share_token: str,
    body: CollectionCreate,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)
    _require_collections(gallery)
    created_by = (body.creator or "").strip()[:100] or "Guest"
    return collection_service.create_collection(
        db, gallery.id, body, storage, created_by=created_by, public_gallery=gallery
    )


@router.patch("/g/{share_token}/collections/{collection_id}", response_model=CollectionResponse)
@limiter.limit("30/minute")
def update_public_collection(
    request: Request,
    share_token: str,
    collection_id: str,
    body: CollectionUpdate,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)
    _require_collections(gallery)
    actor = (body.actor or "").strip()[:100] or "Guest"
    return collection_service.update_collection(
        db, gallery.id, collection_id, body, storage, actor=actor, is_admin=False,
        public_gallery=gallery,
    )


@router.delete("/g/{share_token}/collections/{collection_id}", status_code=204)
@limiter.limit("30/minute")
def delete_public_collection(
    request: Request,
    share_token: str,
    collection_id: str,
    reviewer: str = "",
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)
    _require_collections(gallery)
    actor = (reviewer or "").strip()[:100] or "Guest"
    collection_service.delete_collection(db, gallery.id, collection_id, actor=actor, is_admin=False)


@router.post("/g/{share_token}/images/{image_id}/flag", response_model=ImageResponse)
@limiter.limit("120/minute")
def flag_image(
    request: Request,
    share_token: str,
    image_id: str,
    body: PublicFlagRequest,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)

    image = image_service.public_set_flag(db, gallery, image_id, body.flag)
    return image_service.public_image_response(db, gallery, image, storage, gallery_service.watermark_active(gallery))


@router.post("/g/{share_token}/images/{image_id}/rate", response_model=ImageResponse)
@limiter.limit("120/minute")
def rate_image(
    request: Request,
    share_token: str,
    image_id: str,
    body: PublicRateRequest,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)

    image = image_service.public_set_rating(db, gallery, image_id, body.rating)
    return image_service.public_image_response(db, gallery, image, storage, gallery_service.watermark_active(gallery))


@router.get("/g/{share_token}/likes", response_model=list[str])
def get_likes(
    share_token: str,
    reviewer: str,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    """Image ids in this gallery the reviewer has liked (so the heart shows filled for them)."""
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)
    return like_repo.liked_image_ids(db, gallery.id, reviewer)


@router.post("/g/{share_token}/images/{image_id}/like", response_model=ImageResponse)
@limiter.limit("120/minute")
def like_image(
    request: Request,
    share_token: str,
    image_id: str,
    body: PublicLikeRequest,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)

    image = image_service.public_toggle_like(db, gallery, image_id, body.reviewer)
    return image_service.public_image_response(db, gallery, image, storage, gallery_service.watermark_active(gallery))


@router.get("/g/{share_token}/images/{image_id}/comments", response_model=list[CommentResponse])
def get_comments(
    share_token: str,
    image_id: str,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)

    # Comments switched off → the stored feedback is not public (writes are gated the same way).
    if not gallery.comments_enabled:
        raise CodedHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            code="comments_disabled",
            detail="Comments are not enabled for this gallery",
        )

    # Verify image belongs to this gallery
    image = image_repo.get_by_id(db, image_id)
    if not image or image.gallery_id != gallery.id or image.moderation_status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")

    return comment_service.list_comments(db, image_id)


@router.get("/g/{share_token}/images/{image_id}/medium")
def get_watermarked_medium(
    share_token: str,
    image_id: str,
    request: Request,
    token: str | None = None,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    # `?token=` because these URLs land in <img src>, which can't carry an auth header
    # (same contract as the zip stream).
    return _watermarked_variant(
        "medium", share_token, image_id, request, db, storage,
        gallery_id_from_token or gallery_id_from_token_value(token),
    )


@router.get("/g/{share_token}/images/{image_id}/small")
def get_watermarked_small(
    share_token: str,
    image_id: str,
    request: Request,
    token: str | None = None,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    return _watermarked_variant(
        "small", share_token, image_id, request, db, storage,
        gallery_id_from_token or gallery_id_from_token_value(token),
    )


@router.get("/g/{share_token}/images/{image_id}/thumb")
def get_watermarked_thumb(
    share_token: str,
    image_id: str,
    request: Request,
    token: str | None = None,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    return _watermarked_variant(
        "thumb", share_token, image_id, request, db, storage,
        gallery_id_from_token or gallery_id_from_token_value(token),
    )


@router.get("/g/{share_token}/header-image")
def get_public_header_image(
    share_token: str,
    token: str | None = None,
    db: Session = Depends(get_db),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    """Access-checked gallery header for password-protected / expiring galleries (see
    gallery_service.branding_assets_protected) — the static /branding mount has no auth."""
    return _branding_asset_response(db, share_token, "header", gallery_id_from_token or gallery_id_from_token_value(token))


@router.get("/g/{share_token}/cover-image")
def get_public_cover_image(
    share_token: str,
    token: str | None = None,
    db: Session = Depends(get_db),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    """Access-checked uploaded cover — same rules as the header route above."""
    return _branding_asset_response(db, share_token, "cover", gallery_id_from_token or gallery_id_from_token_value(token))


def _branding_asset_response(db: Session, share_token: str, kind: str, access: GalleryAccess | None):
    gallery, path = gallery_service.public_branding_asset_path(db, share_token, kind)
    _require_gallery_access(gallery, access)
    # New uploads are re-encoded JPEGs (store_branding_image); guess anyway for older files.
    # `private`: the response is per-token for locked galleries — no shared cache may keep it.
    media_type = mimetypes.guess_type(path)[0] or "image/jpeg"
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "private, max-age=3600"})


@router.get("/g/{share_token}/images/{image_id}/original")
def get_public_original(
    share_token: str,
    image_id: str,
    token: str | None = None,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    """Access-checked original for protected galleries (see gallery_service.variants_protected):
    the per-photo download link and the <video> source, which can't use the unauthenticated static
    mount there. Same gates as the serializer that hands out the URL — originals of still images
    only with downloads on and no watermark; video always plays (it can't be watermarked)."""
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token or gallery_id_from_token_value(token))

    image = image_repo.get_by_id(db, image_id)
    if not image or image.gallery_id != gallery.id or image.moderation_status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")
    if not image.is_video and not gallery_service.originals_downloadable(gallery):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Downloads are disabled for this gallery")

    src_path = os.path.join(app_settings.upload_dir, gallery.id, "original", image.stored_filename)
    if not os.path.exists(src_path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image file not found")
    # Video streams inline (Range requests for seeking); a still is a download under its real name.
    # `private`: the response is per-token — a shared cache must never hand it to the next visitor.
    return FileResponse(
        src_path,
        media_type=image.mime_type,
        filename=image.original_filename,
        content_disposition_type="inline" if image.is_video else "attachment",
        # Without X-Accel-Buffering nginx would copy up to 1 GB of every request into its temp folder,
        # and a player seeking through a video makes many.
        headers={"Cache-Control": "private, max-age=3600", "X-Accel-Buffering": "no"},
    )


def _watermarked_variant(
    variant: str,
    share_token: str,
    image_id: str,
    request: Request,
    db: Session,
    storage: StorageProvider,
    gallery_id_from_token: GalleryAccess | None,
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)

    image = image_repo.get_by_id(db, image_id)
    if not image or image.gallery_id != gallery.id or image.moderation_status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")

    src_path = os.path.join(app_settings.upload_dir, gallery.id, variant, image.stored_filename)
    if not os.path.exists(src_path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image file not found")

    ws: dict = {}
    if gallery.watermark_settings:
        try:
            ws = json.loads(gallery.watermark_settings)
        except Exception:
            pass

    # Password galleries ride a per-token URL — keep shared caches out of it.
    cache_control = "private, max-age=3600" if gallery.password_hash else "public, max-age=3600"

    if not watermark_service.is_active(ws):
        return FileResponse(src_path, media_type="image/jpeg", headers={"Cache-Control": cache_control})

    try:
        cache_path, etag = watermark_service.composited_variant(
            gallery.id, image.id, variant, src_path, ws,
            gallery_service.media_version(image.stored_filename),
        )
    except watermark_service.WatermarkUnavailable:
        # Better no picture than one without its mark. Not cached, so it's back once that's fixed.
        raise CodedHTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code="watermark_unavailable",
            detail="The watermark of this gallery can't be applied",
            headers={"Cache-Control": "no-store"},
        ) from None
    headers = {"Cache-Control": cache_control, "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)

    return FileResponse(cache_path, media_type="image/jpeg", headers=headers)


@router.get("/g/{share_token}/votes", response_model=list[VoteResponse])
def get_votes(
    share_token: str,
    reviewer: str,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)
    if not gallery.enable_team_voting:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Team voting not enabled")
    return vote_repo.get_votes_for_reviewer(db, gallery.id, reviewer)


@router.put("/g/{share_token}/images/{image_id}/vote", response_model=VoteResponse)
@limiter.limit("120/minute")
def set_vote(
    request: Request,
    share_token: str,
    image_id: str,
    body: VoteCreate,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)
    # Same gate as the shared flag/rating writes: reviewing must be active here (Review mode or the
    # client mode switch — `enable_team_voting` alone cascades onto Showcase children) and ratings
    # must be on (`color_flags_enabled` is the generic per-gallery ratings gate in every mode).
    if not gallery.enable_team_voting or not gallery.color_flags_enabled \
            or not gallery_service.review_active(gallery):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Team voting not enabled")

    image = image_repo.get_by_id(db, image_id)
    if not image or image.gallery_id != gallery.id or image.moderation_status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")

    # Write only the field the client actually sent (flags vs stars mode); the other stays put.
    sets_rating = "rating" in body.model_fields_set
    vote = vote_repo.upsert(
        db, image_id, gallery.id, body.reviewer_name,
        rating=body.rating if sets_rating else None,
        color_flag=None if sets_rating else body.color_flag,
    )
    meta = {"rating": body.rating} if sets_rating else {"flag": body.color_flag}
    try:
        activity_repo.log(db, gallery.id, "voted", body.reviewer_name, image_id=image_id, meta=meta)
    except Exception:
        pass
    notification_service.enqueue(db, gallery.id, "flag", body.reviewer_name, meta={"image_id": image_id, **meta})
    realtime_publish(gallery.id, "vote", image_id=image_id)
    return vote


@router.post("/g/{share_token}/images/{image_id}/comments", response_model=CommentResponse, status_code=201)
@limiter.limit("30/minute")
def add_comment(
    request: Request,
    share_token: str,
    image_id: str,
    body: CommentCreate,
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)

    if not gallery_service.review_active(gallery):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Gallery is not in collaboration mode")
    if not gallery.comments_enabled:
        raise CodedHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            code="comments_disabled",
            detail="Comments are not enabled for this gallery",
        )

    image = image_repo.get_by_id(db, image_id)
    if not image or image.gallery_id != gallery.id or image.moderation_status != "approved":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")

    # Anchored comments (annotations) ride the same endpoint but need the per-gallery toggle.
    if body.anchor is not None and not gallery.annotations_enabled:
        raise CodedHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            code="annotations_disabled",
            detail="Annotations are not enabled for this gallery",
        )

    return comment_service.add_comment(db, image_id, body)


@router.delete("/g/{share_token}/images/{image_id}/comments/{comment_id}", status_code=204)
@limiter.limit("30/minute")
def public_delete_comment(
    request: Request,
    share_token: str,
    image_id: str,
    comment_id: str,
    reviewer: str = "",
    db: Session = Depends(get_db),
    storage: StorageProvider = Depends(get_storage),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, gallery_id_from_token)
    # Same gates as creating a comment: every client write goes through review_active, so a gallery
    # switched to Showcase (or with comments turned off) is read-only for comments too.
    if not gallery_service.review_active(gallery):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Gallery is not in collaboration mode")
    if not gallery.comments_enabled:
        raise CodedHTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            code="comments_disabled",
            detail="Comments are not enabled for this gallery",
        )
    # Public callers may only delete their own (author_name matches the reviewer name they pass).
    comment_service.delete_comment(db, gallery.id, image_id, comment_id, requester_name=reviewer)


def _downloadable_gallery(db: Session, share_token: str, access: GalleryAccess | None):
    """The gallery behind the link, if this visitor may download from it."""
    gallery = gallery_service.resolve_public_gallery(db, share_token)
    _require_gallery_access(gallery, access)
    if not gallery_service.originals_downloadable(gallery):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Downloads are disabled for this gallery")
    return gallery


def _id_set(joined: str) -> set[str]:
    return {part for part in joined.split(",") if part}


@router.post("/g/{share_token}/zip/check", response_model=PublicZipSelection)
@limiter.limit("60/minute")
def prepare_public_zip(
    request: Request,
    share_token: str,
    body: PublicZipRequest,
    db: Session = Depends(get_db),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    """Pre-flight for the streaming download: the same gates as `/zip/stream` (token, downloads
    on, non-empty selection). The browser can't recover from a non-2xx on a navigation — it would
    show the JSON error instead of the gallery — so the client checks here first. The answer is the
    key to open `/zip/stream` with; the selection itself is too long for a URL (zip_selection.py)."""
    gallery = _downloadable_gallery(db, share_token, gallery_id_from_token)
    image_ids = None if body.images is None else set(body.images)
    selection = gallery_service.public_zip_selection(db, gallery, image_ids, set(body.subs))
    return PublicZipSelection(selection=zip_selection.remember(selection))


@router.get("/g/{share_token}/zip/check", status_code=204)
@limiter.limit("60/minute")
def check_public_zip(
    request: Request,
    share_token: str,
    subs: str = Query(""),
    images: str = Query(""),
    db: Session = Depends(get_db),
    gallery_id_from_token: GalleryAccess | None = Depends(get_optional_gallery_token),
):
    """The same check with the selection in the URL, for short ones (scripts, pages loaded before
    an upgrade)."""
    gallery = _downloadable_gallery(db, share_token, gallery_id_from_token)
    gallery_service.public_zip_selection(db, gallery, _id_set(images) or None, _id_set(subs))
    return Response(status_code=204)


@router.get("/g/{share_token}/zip/stream")
@limiter.limit("60/minute")
def stream_public_zip(
    request: Request,
    share_token: str,
    selection: str = Query("", description="Key of a selection prepared with POST /zip/check"),
    subs: str = Query("", description="Comma-separated sub-gallery share tokens to include"),
    images: str = Query("", description="Comma-separated image ids (filtered single-gallery download)"),
    token: str | None = Query(None, description="Gallery JWT (browsers can't set an auth header on a download)"),
    db: Session = Depends(get_db),
    is_admin: bool = Depends(get_optional_admin),
):
    """Stream the gallery (+ selected sub-galleries, or a filtered image selection) as a ZIP, built
    on the fly with no temp file and a real Content-Length — no "preparing" step. STORED makes the
    archive size exact and computable up front. See docs/architecture/streaming-zip-downloads.md."""
    # A browser navigation can't carry an Authorization header, so the gallery JWT rides in ?token=.
    gallery = _downloadable_gallery(db, share_token, gallery_id_from_token_value(token))
    if selection:
        wanted = zip_selection.recall(selection, gallery.id)
        if wanted is None:
            raise CodedHTTPException(
                status_code=status.HTTP_410_GONE,
                code="zip_selection_expired",
                detail="This download has expired. Please start it again from the gallery.",
            )
    else:
        wanted = gallery_service.public_zip_selection(db, gallery, _id_set(images) or None, _id_set(subs))
    members = gallery_service.public_zip_members(db, gallery, wanted)
    zs = open_zip_stream(members)
    content_length = len(zs)

    # Same notify + log as the job path, fired as the stream starts; skip the photographer's own.
    if not is_admin:
        activity_service.log_download(db, gallery.id, request, len(members))
        notification_service.enqueue(db, gallery.id, "download", meta={"count": len(members)})

    filename = f"{safe_folder(gallery.name)}.zip"
    return StreamingResponse(
        iter(zs),
        media_type="application/zip",
        headers={
            "Content-Disposition": attachment_disposition(filename),
            "Content-Length": str(content_length),
        },
    )

