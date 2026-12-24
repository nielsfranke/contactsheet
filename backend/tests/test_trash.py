# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Deleting has to take the files off the public paths. nginx serves /uploads and /branding straight
from disk, so a photo that is only marked as deleted stays reachable for everybody with its link."""

import io
import os
import re
import zipfile
from datetime import datetime, timedelta, timezone

from app.config import settings as cfg
from app.models.gallery import Gallery
from app.models.image import Image
from app.storage import trash
from app.tasks import trash_task

from .helpers import add_image, files_below, jpeg_bytes, make_gallery, png_bytes, stored_name, upload

VARIANTS = ("original", "thumb", "small", "medium")


def _trashed() -> set[str]:
    """Files in the trash, relative to their batch folder."""
    return {path.split(os.sep, 1)[1] for path in files_below(trash.root())}


def _public(area: str = "") -> set[str]:
    """Files at a path nginx serves (uploads minus the trash)."""
    root = area or cfg.upload_dir
    return {p for p in files_below(root) if not p.startswith(trash.DIR_NAME + os.sep)}


def test_deleted_photo_leaves_the_public_folder(admin_client, db):
    g = make_gallery(admin_client, "G")
    kept, gone = upload(admin_client, g["id"], "kept.png"), upload(admin_client, g["id"], "gone.png")
    assert len(_public()) == 8

    assert admin_client.delete(f"/api/images/{gone}").status_code == 204

    assert _public() == {f"{g['id']}/{v}/{stored_name(kept)}" for v in VARIANTS}
    assert _trashed() == {f"uploads/{g['id']}/{v}/{stored_name(gone)}" for v in VARIANTS}
    assert db.get(Image, gone).files_trashed_at is not None
    # Even without the nginx rule nobody could guess the way to it.
    [batch] = os.listdir(trash.root())
    assert re.fullmatch(r"\d{8}-[0-9a-f]{32}", batch)


def test_deleted_gallery_takes_its_whole_subtree_along(admin_client):
    g = make_gallery(admin_client, "Parent")
    child = make_gallery(admin_client, "Child", parent_id=g["id"])
    upload(admin_client, g["id"])
    upload(admin_client, child["id"])
    for kind in ("header", "cover"):
        r = admin_client.post(
            f"/api/galleries/{g['id']}/{kind}-image", files={"file": ("h.jpg", jpeg_bytes(), "image/jpeg")}
        )
        assert r.status_code == 200, r.text
    r = admin_client.post(f"/api/galleries/{g['id']}/watermark", files={"file": ("w.png", png_bytes(), "image/png")})
    assert r.status_code == 200, r.text
    other = make_gallery(admin_client, "Other")
    upload(admin_client, other["id"])

    assert admin_client.delete(f"/api/galleries/{g['id']}").status_code == 204

    assert {p.split(os.sep)[0] for p in _public()} == {other["id"]}
    assert _public(cfg.branding_dir) == set() and _public(cfg.watermarks_dir) == set()
    trashed = _trashed()
    assert sum(p.startswith(f"uploads/{g['id']}/") for p in trashed) == 4
    assert sum(p.startswith(f"uploads/{child['id']}/") for p in trashed) == 4
    assert sum(p.startswith("branding/gallery-headers/") for p in trashed) == 1
    assert sum(p.startswith("branding/gallery-covers/") for p in trashed) == 1
    assert sum(p.startswith("watermarks/") for p in trashed) == 1


def test_emptied_gallery_keeps_only_its_shell(admin_client):
    g = make_gallery(admin_client, "G")
    child = make_gallery(admin_client, "Child", parent_id=g["id"])
    upload(admin_client, g["id"])
    upload(admin_client, child["id"])
    assert admin_client.delete(f"/api/galleries/{g['id']}/contents").status_code == 204
    assert _public() == set()
    assert len(_trashed()) == 8


def test_photos_deleted_before_the_upgrade_follow_at_startup(admin_client, db):
    """Instances upgrading to this version hold deleted rows whose files never moved."""
    g = make_gallery(admin_client, "G")
    image_id = upload(admin_client, g["id"])
    db.get(Image, image_id).deleted_at = datetime.now(timezone.utc) - timedelta(days=90)
    db.commit()
    assert len(_public()) == 4
    trash_task.sweep()
    assert _public() == set() and len(_trashed()) == 4


def test_a_file_that_cannot_be_moved_is_tried_again(admin_client, db, monkeypatch):
    g = make_gallery(admin_client, "G")
    image_id = upload(admin_client, g["id"])
    real_put = trash.put_image
    monkeypatch.setattr(trash, "put_image", lambda *a: (_ for _ in ()).throw(OSError("read-only file system")))
    assert admin_client.delete(f"/api/images/{image_id}").status_code == 204  # the delete itself holds
    assert len(_public()) == 4
    assert db.get(Image, image_id).files_trashed_at is None

    monkeypatch.setattr(trash, "put_image", real_put)
    trash_task.sweep()
    db.expire_all()
    assert _public() == set()
    assert db.get(Image, image_id).files_trashed_at is not None


def test_watermarked_copies_of_a_deleted_photo_are_dropped(admin_client):
    g = make_gallery(admin_client, "G")
    image_id = upload(admin_client, g["id"])
    cache = os.path.join(cfg.upload_dir, g["id"], "thumb-wm")
    os.makedirs(cache)
    for name in (f"{image_id}_v_s.jpg", "another-photo_v_s.jpg"):
        open(os.path.join(cache, name), "wb").close()
    admin_client.delete(f"/api/images/{image_id}")
    assert os.listdir(cache) == ["another-photo_v_s.jpg"]


def _batch(days_old: int) -> str:
    day = datetime.now(timezone.utc) - timedelta(days=days_old)
    path = os.path.join(trash.root(), f"{day:%Y%m%d}-{'ab' * 16}")
    os.makedirs(path)
    return path


def test_trash_is_erased_after_the_retention(monkeypatch):
    monkeypatch.setattr(cfg, "trash_retention_days", 30)
    expired, fresh = _batch(30), _batch(29)
    foreign = os.path.join(trash.root(), "put-here-by-someone")
    os.makedirs(foreign)
    assert trash.purge_expired() == 1
    assert not os.path.exists(expired)
    assert os.path.isdir(fresh) and os.path.isdir(foreign)


def test_retention_zero_erases_at_once(admin_client, monkeypatch):
    monkeypatch.setattr(cfg, "trash_retention_days", 0)
    g = make_gallery(admin_client, "G")
    for name in ("a.png", "b.png"):  # the second delete on the same day must be erased just the same
        admin_client.delete(f"/api/images/{upload(admin_client, g['id'], name)}")
        assert files_below(cfg.upload_dir) == set()


def test_running_download_survives_a_deletion(admin_client):
    """The archive's size is announced up front, so a photo missing half-way broke the whole ZIP."""
    from app.tasks.zip_task import open_zip_stream

    g = make_gallery(admin_client, "G")
    ids = [upload(admin_client, g["id"], f"{n}.png", png_bytes(size=(64, 64))) for n in range(3)]
    members = [
        (os.path.join(cfg.upload_dir, g["id"], "original", stored_name(i)), f"{n}.png")
        for n, i in enumerate(ids)
    ]
    stream = open_zip_stream(members)
    announced = len(stream)
    chunks = iter(stream)
    data = next(chunks)
    admin_client.delete(f"/api/images/{ids[2]}")
    data += b"".join(chunks)
    assert len(data) == announced
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.testzip() is None and zf.namelist() == ["0.png", "1.png", "2.png"]


def test_trash_is_not_served(admin_client, start_app):
    """Same rule as in nginx.conf for setups that let the app serve the media folders itself."""
    g = make_gallery(admin_client, "G")
    kept, gone = upload(admin_client, g["id"], "kept.png"), upload(admin_client, g["id"], "gone.png")
    admin_client.delete(f"/api/images/{gone}")
    [batch] = os.listdir(trash.root())
    with start_app() as running:
        assert running.get(f"/uploads/{g['id']}/thumb/{stored_name(kept)}").status_code == 200
        assert running.get(f"/uploads/{g['id']}/thumb/{stored_name(gone)}").status_code == 404
        path = f"/uploads/{trash.DIR_NAME}/{batch}/uploads/{g['id']}/thumb/{stored_name(gone)}"
        assert os.path.exists(os.path.join(cfg.upload_dir, path.removeprefix("/uploads/")))
        assert running.get(path).status_code == 404


def test_restart_picks_up_where_it_stopped(admin_client, db, monkeypatch, start_app):
    """Startup resumes both kinds of open work: unmoved files and unrendered photos."""
    from app.tasks import image_processing

    monkeypatch.setattr(image_processing, "submit_image_processing", image_processing.process_image)
    g = make_gallery(admin_client, "G")
    waiting, gone = upload(admin_client, g["id"], "waiting.png"), upload(admin_client, g["id"], "gone.png")
    db.get(Image, waiting).processing_status = "pending"
    db.get(Image, gone).deleted_at = datetime.now(timezone.utc)
    db.commit()
    with start_app():
        db.expire_all()
        assert db.get(Image, waiting).processing_status == "done"
        assert db.get(Image, gone).files_trashed_at is not None
    assert {os.path.basename(p) for p in _public()} == {stored_name(waiting)}


def test_deleted_gallery_with_missing_files_is_settled(admin_client, db):
    """Rows without files (an old clean-up removed them) must not come up again every hour."""
    g = make_gallery(admin_client, "G")
    add_image(g["id"])
    admin_client.delete(f"/api/galleries/{g['id']}")
    assert db.get(Gallery, g["id"]).files_trashed_at is not None
    assert _trashed() == set()


def test_settings_tell_how_long_deleted_files_stay(admin_client, monkeypatch):
    assert admin_client.get("/api/admin/settings").json()["trash_retention_days"] == 30
    monkeypatch.setattr(cfg, "trash_retention_days", 0)
    assert admin_client.patch("/api/admin/settings", json={"tagline": "x"}).json()["trash_retention_days"] == 0
