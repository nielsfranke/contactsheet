# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Deleting has to take the files off the public paths. nginx serves /uploads and /branding straight
from disk, so a photo that is only marked as deleted stays reachable for everybody with its link."""

import asyncio
import errno
import io
import os
import re
import shutil
import zipfile
from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings as cfg
from app.models.gallery import Gallery
from app.models.image import Image
from app.services import gallery_service
from app.storage import trash
from app.storage.local import LocalStorage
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


def _age_trash(days: int) -> None:
    """Make everything in the trash look as if it had been deleted ``days`` ago."""
    day = datetime.now(timezone.utc) - timedelta(days=days)
    for name in os.listdir(trash.root()):
        os.rename(os.path.join(trash.root(), name), os.path.join(trash.root(), f"{day:%Y%m%d}{name[8:]}"))


def _revive(db, *rows) -> None:
    """The rows as an older copy of the database has them: live."""
    for model, row_id in rows:
        db.get(model, row_id).deleted_at = None
    db.commit()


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
    add_image(g["id"], original=None)
    admin_client.delete(f"/api/galleries/{g['id']}")
    assert db.get(Gallery, g["id"]).files_trashed_at is not None
    assert _trashed() == set()


def test_settings_tell_how_long_deleted_files_stay(admin_client, monkeypatch):
    assert admin_client.get("/api/admin/settings").json()["trash_retention_days"] == 30
    monkeypatch.setattr(cfg, "trash_retention_days", 0)
    assert admin_client.patch("/api/admin/settings", json={"tagline": "x"}).json()["trash_retention_days"] == 0


# --- A photo is never lost to the trash -----------------------------------------------------------
# Deleting a gallery moves its whole folder, and what is in there is erased some day. So every photo
# that is still wanted has to get its files out, however closely the clicks follow each other.


def _files_of(gallery_id: str, image_id: str) -> set[str]:
    return {f"{gallery_id}/{v}/{stored_name(image_id)}" for v in VARIANTS}


@pytest.fixture
def two_galleries(admin_client):
    a, b = (make_gallery(admin_client, name)["id"] for name in "AB")
    return a, b, [upload(admin_client, a, f"{n}.png") for n in range(4)]


def test_photos_can_still_be_taken_out_of_a_deleted_gallery(admin_client, two_galleries):
    """Drag all photos to another gallery, then delete the old one: the page sends one request per
    photo, and most of them arrive after the gallery is gone."""
    a, b, (first, second, third, fourth) = two_galleries
    assert admin_client.post(f"/api/images/{first}/move", json={"target_gallery_id": b}).status_code == 200
    assert admin_client.delete(f"/api/galleries/{a}").status_code == 204

    assert admin_client.post(f"/api/images/{second}/move", json={"target_gallery_id": b}).status_code == 200
    r = admin_client.post(
        f"/api/galleries/{a}/images/transfer",
        json={"image_ids": [third], "target_gallery_id": b, "operation": "move"},
    )
    assert r.status_code == 200, r.text
    r = admin_client.post(
        f"/api/galleries/{a}/images/transfer",
        json={"image_ids": [fourth], "target_gallery_id": b, "operation": "copy"},
    )
    assert r.status_code == 200, r.text

    listed = [i["id"] for i in admin_client.get(f"/api/galleries/{b}/images").json()]
    assert listed[:3] == [first, second, third] and len(listed) == 4
    assert _public() == set().union(*(_files_of(b, i) for i in listed))
    assert _trashed() == {f"uploads/{p}" for p in _files_of(a, fourth)}  # only the copied one stays


def test_undo_works_after_the_target_was_deleted(admin_client, two_galleries):
    a, b, (photo, *_) = two_galleries
    admin_client.post(f"/api/images/{photo}/move", json={"target_gallery_id": b})
    admin_client.delete(f"/api/galleries/{b}")
    assert admin_client.post(f"/api/images/{photo}/move", json={"target_gallery_id": a}).status_code == 200
    assert _files_of(a, photo) <= _public()


def test_photo_without_its_file_stays_where_it_is(admin_client, db, two_galleries):
    """Media disk not mounted, or the file is lost: a row pointing to the new gallery would make sure
    that the file isn't found any more when it comes back."""
    a, b, ids = two_galleries
    os.remove(os.path.join(cfg.upload_dir, a, "original", stored_name(ids[2])))
    before, galleries = _public(), len(admin_client.get("/api/galleries").json())

    def refused(r) -> bool:
        return r.status_code == 409 and r.json()["code"] == "original_missing"

    assert refused(admin_client.post(f"/api/images/{ids[2]}/move", json={"target_gallery_id": b}))
    for operation in ("move", "copy"):
        assert refused(admin_client.post(
            f"/api/galleries/{a}/images/transfer",
            json={"image_ids": ids, "target_gallery_id": b, "operation": operation},
        ))
        assert refused(admin_client.post(
            f"/api/galleries/{a}/derive", json={"name": "New", "image_ids": ids, "operation": operation}
        ))
    assert _public() == before
    assert {db.get(Image, i).gallery_id for i in ids} == {a}
    assert admin_client.get(f"/api/galleries/{b}/images").json() == []
    assert len(admin_client.get("/api/galleries").json()) == galleries


def test_bulk_move_that_breaks_off_keeps_photos_and_files_together(admin_client, monkeypatch, two_galleries):
    a, b, ids = two_galleries
    real_move = LocalStorage.move

    def disk_error_at_the_third(self, src, dst):
        if stored_name(ids[2]) in src:
            raise OSError(errno.EIO, "Input/output error")
        return real_move(self, src, dst)

    monkeypatch.setattr(LocalStorage, "move", disk_error_at_the_third)
    with pytest.raises(OSError, match="Input/output"):
        admin_client.post(
            f"/api/galleries/{a}/images/transfer",
            json={"image_ids": ids, "target_gallery_id": b, "operation": "move"},
        )
    for gallery_id, expected in ((b, ids[:2]), (a, ids[2:])):
        assert [i["id"] for i in admin_client.get(f"/api/galleries/{gallery_id}/images").json()] == expected
        assert {p for p in _public() if p.startswith(gallery_id)} == set().union(*(_files_of(gallery_id, i) for i in expected))


@pytest.mark.parametrize("retention", [30, 0])
@pytest.mark.parametrize("bulk", [True, False])
def test_target_deleted_during_a_move(admin_client, db, monkeypatch, two_galleries, retention, bulk):
    """What was moved into it goes along. The rows aren't written yet when its files leave, so the
    database still has the photos in the old gallery: nothing may be "put back" there."""
    a, b, ids = two_galleries
    monkeypatch.setattr(cfg, "trash_retention_days", retention)
    real_move = LocalStorage.move
    trigger = stored_name(ids[2] if bulk else ids[0])

    def move(self, src, dst):
        moved = real_move(self, src, dst)
        if src.endswith(f"original/{trigger}"):
            gallery_service.delete_gallery(db, b)
            trash_task.sweep(full=True)
        return moved

    monkeypatch.setattr(LocalStorage, "move", move)
    if bulk:
        admin_client.post(
            f"/api/galleries/{a}/images/transfer",
            json={"image_ids": ids, "target_gallery_id": b, "operation": "move"},
        )
    else:
        admin_client.post(f"/api/images/{ids[0]}/move", json={"target_gallery_id": b})
    left = [i["id"] for i in admin_client.get(f"/api/galleries/{a}/images").json()]
    assert len(left) == (0 if bulk else 3)
    assert _public() == set().union(*(_files_of(a, i) for i in left))
    assert len(_trashed()) == (0 if retention == 0 else 4 * (4 - len(left)))


def test_gallery_deleted_during_an_upload(admin_client, db, monkeypatch):
    """Its folder has gone to the trash by the time the last files arrive."""
    g = make_gallery(admin_client, "G")["id"]
    real_save = LocalStorage.save

    def save(self, path, data):
        gallery_service.delete_gallery(db, g)
        return real_save(self, path, data)

    monkeypatch.setattr(LocalStorage, "save", save)
    upload(admin_client, g)
    assert _public() == set() and len(_trashed()) == 1


def test_a_preview_that_cannot_be_moved_does_not_split_the_photo(admin_client, monkeypatch, two_galleries):
    a, b, (photo, *_) = two_galleries
    real_move = LocalStorage.move

    def move(self, src, dst):
        if "/small/" in src:
            raise PermissionError(errno.EACCES, "Permission denied")
        return real_move(self, src, dst)

    monkeypatch.setattr(LocalStorage, "move", move)
    assert admin_client.post(f"/api/images/{photo}/move", json={"target_gallery_id": b}).status_code == 200
    assert f"{b}/original/{stored_name(photo)}" in _public()


def test_files_come_back_with_an_older_database(admin_client, db):
    """An operator who puts last night's copy of the database file back has photos in it that were
    deleted since. A start must bring their files back, long before the trash is erased."""
    g, elsewhere, gone = (make_gallery(admin_client, name)["id"] for name in ("G", "Elsewhere", "Gone"))
    photo, moved, deleted = (upload(admin_client, g, f"{n}.png") for n in range(3))
    inside = upload(admin_client, gone)
    for kind in ("header", "cover"):
        admin_client.post(
            f"/api/galleries/{gone}/{kind}-image", files={"file": ("h.jpg", jpeg_bytes(), "image/jpeg")}
        )
    admin_client.post(f"/api/galleries/{gone}/watermark", files={"file": ("w.png", png_bytes(), "image/png")})
    assets = _public(cfg.branding_dir), _public(cfg.watermarks_dir)
    assert len(assets[0]) == 2 and len(assets[1]) == 1
    for image_id in (photo, moved, deleted):
        admin_client.delete(f"/api/images/{image_id}")
    admin_client.delete(f"/api/galleries/{gone}")
    assert _public() == set()

    _revive(db, (Image, photo), (Image, moved), (Gallery, gone))
    db.get(Image, moved).gallery_id = elsewhere  # the copy knows it in another gallery
    db.commit()
    _age_trash(days=31)
    trash_task.sweep(full=True)

    assert _public() == _files_of(g, photo) | _files_of(elsewhere, moved) | _files_of(gone, inside)
    assert (_public(cfg.branding_dir), _public(cfg.watermarks_dir)) == assets
    assert _trashed() == set()  # the photo that is still deleted has been erased, its time was up


def test_a_file_at_its_place_is_never_overwritten(admin_client, db):
    g = make_gallery(admin_client, "G")["id"]
    photo = upload(admin_client, g)
    admin_client.delete(f"/api/images/{photo}")
    _revive(db, (Image, photo))
    original = os.path.join(cfg.upload_dir, g, "original", stored_name(photo))
    with open(original, "wb") as f:
        f.write(b"put back by hand")
    trash_task.sweep(full=True)
    with open(original, "rb") as f:
        assert f.read() == b"put back by hand"
    assert _public() == _files_of(g, photo)


def test_nothing_is_erased_while_a_live_photo_is_stuck_in_the_trash(admin_client, db, monkeypatch):
    g = make_gallery(admin_client, "G")["id"]
    photo = upload(admin_client, g)
    admin_client.delete(f"/api/images/{photo}")
    _revive(db, (Image, photo))
    _age_trash(days=31)

    def refuse(src, dst):
        raise OSError(errno.EIO, "Input/output error")

    with monkeypatch.context() as m:
        m.setattr(trash, "move_file", refuse)
        trash_task.sweep(full=True)
    assert len(_trashed()) == 4
    trash_task.sweep(full=True)
    assert _public() == _files_of(g, photo) and _trashed() == set()


# --- A deleted photo never stays public ------------------------------------------------------------


def test_ticked_off_rows_are_looked_at_again(admin_client, db):
    """The media disk wasn't mounted during the first start: nothing to move, everything ticked off.
    Or a full backup, restored later, brings the file of a deleted photo back."""
    g, h = (make_gallery(admin_client, name)["id"] for name in "GH")
    photo, other = upload(admin_client, g), upload(admin_client, h)
    now = datetime.now(timezone.utc)
    for row in (db.get(Image, photo), db.get(Gallery, h)):
        row.deleted_at = row.files_trashed_at = now
    db.commit()
    trash_task.sweep()
    assert _public() == _files_of(g, photo) | _files_of(h, other)  # not every hour
    trash_task.sweep(full=True)
    assert _public() == set() and len(_trashed()) == 8


def test_the_preview_sync_brings_nothing_back(admin_client, db):
    """It runs at every start, side by side with the sweep that clears out the deleted galleries."""
    from app.tasks.preview_upgrade import regenerate_missing_previews

    g = make_gallery(admin_client, "G")["id"]
    photo = upload(admin_client, g)
    thumb = os.path.join(cfg.upload_dir, g, "thumb", stored_name(photo))
    os.remove(thumb)
    db.get(Gallery, g).deleted_at = datetime.now(timezone.utc)
    db.commit()
    regenerate_missing_previews()
    assert not os.path.exists(thumb)


def test_deleting_again_after_a_revival(admin_client, db):
    g, h = (make_gallery(admin_client, name)["id"] for name in "GH")
    child = make_gallery(admin_client, "Child", parent_id=h)["id"]
    photo, inside, below = upload(admin_client, g), upload(admin_client, h), upload(admin_client, child)
    admin_client.delete(f"/api/images/{photo}")
    admin_client.delete(f"/api/galleries/{h}")
    _revive(db, (Image, photo), (Gallery, h), (Gallery, child))  # files_trashed_at stays behind
    trash_task.sweep(full=True)
    assert _public() == _files_of(g, photo) | _files_of(h, inside) | _files_of(child, below)

    admin_client.delete(f"/api/galleries/{g}/contents")
    admin_client.delete(f"/api/galleries/{h}")
    assert _public() == set()


needs_permissions = pytest.mark.skipif(os.geteuid() == 0, reason="root may write everywhere")


@needs_permissions
def test_a_folder_the_app_may_not_change(admin_client, db, caplog):
    """Copied in or restored as root. `shutil.move` left a copy in the trash with every attempt."""
    a, b = (make_gallery(admin_client, name)["id"] for name in "AB")
    stuck, fine = upload(admin_client, a), upload(admin_client, b)
    folders = [os.path.join(cfg.upload_dir, a, v) for v in VARIANTS] + [os.path.join(cfg.upload_dir, a)]
    for folder in folders:
        os.chmod(folder, 0o555)
    try:
        for url in (f"/api/images/{stuck}", f"/api/images/{fine}"):
            assert admin_client.delete(url).status_code == 204
        trash_task.sweep()
        assert _public() == _files_of(a, stuck)
        assert _trashed() == {f"uploads/{p}" for p in _files_of(b, fine)}  # not held up by the other
        assert db.get(Image, stuck).files_trashed_at is None
        assert "still reachable" in caplog.text
    finally:
        for folder in folders:
            os.chmod(folder, 0o755)
    trash_task.sweep()
    assert _public() == set() and len(_trashed()) == 8


@needs_permissions
def test_a_folder_the_app_may_not_even_look_into(admin_client, db):
    """`os.path.lexists` says "not there", and the row was ticked off with the file still public."""
    g = make_gallery(admin_client, "G")["id"]
    photo = upload(admin_client, g)
    folder = os.path.join(cfg.upload_dir, g)
    cache = os.path.join(folder, "thumb-wm")
    os.makedirs(cache)
    os.chmod(cache, 0)  # tidying up the watermark cache must not get in the way either
    os.chmod(folder, 0)
    try:
        assert admin_client.delete(f"/api/images/{photo}").status_code == 204
        assert db.get(Image, photo).files_trashed_at is None
        os.chmod(folder, 0o755)
        trash_task.sweep()
        assert _public() == set() and len(_trashed()) == 4
    finally:
        os.chmod(folder, 0o755)
        os.chmod(cache, 0o755)


@needs_permissions
def test_a_gallery_is_emptied_as_far_as_possible(admin_client):
    """Its folder can't be renamed, but what is in it can go."""
    g = make_gallery(admin_client, "G")["id"]
    upload(admin_client, g)
    folder = os.path.join(cfg.upload_dir, g)
    os.chmod(folder, 0o555)
    os.chmod(os.path.join(folder, "original"), 0o555)
    try:
        admin_client.delete(f"/api/galleries/{g}")
        assert {p.split("/")[1] for p in _public()} == {"original"}
        assert len(_trashed()) == 3
    finally:
        os.chmod(folder, 0o755)
        os.chmod(os.path.join(folder, "original"), 0o755)
    trash_task.sweep()
    assert _public() == set() and len(_trashed()) == 4


@pytest.fixture
def two_volumes(monkeypatch):
    """Branding and uploads on different disks (the usual setup with a separate media disk): no
    rename between them."""
    real_rename = os.rename

    def rename(src, dst, **kwargs):
        if src.startswith(cfg.branding_dir) != dst.startswith(cfg.branding_dir):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        real_rename(src, dst, **kwargs)

    monkeypatch.setattr(os, "rename", rename)


def test_headers_cross_the_volumes_both_ways(admin_client, db, two_volumes):
    g = make_gallery(admin_client, "G")["id"]
    data = jpeg_bytes(size=(64, 64))
    admin_client.post(f"/api/galleries/{g}/header-image", files={"file": ("h.jpg", data, "image/jpeg")})
    [header] = _public(cfg.branding_dir)
    with open(os.path.join(cfg.branding_dir, header), "rb") as f:
        stored = f.read()
    admin_client.delete(f"/api/galleries/{g}")
    assert _public(cfg.branding_dir) == set() and _trashed() == {f"branding/{header}"}
    assert not os.path.exists(os.path.join(cfg.branding_dir, "gallery-headers", g))

    _revive(db, (Gallery, g))
    trash_task.sweep(full=True)
    with open(os.path.join(cfg.branding_dir, header), "rb") as f:
        assert f.read() == stored
    assert _trashed() == set()


def test_a_copy_goes_again_when_the_source_has_to_stay(admin_client, monkeypatch, two_volumes):
    g = make_gallery(admin_client, "G")["id"]
    admin_client.post(f"/api/galleries/{g}/header-image", files={"file": ("h.jpg", jpeg_bytes(), "image/jpeg")})
    real_remove = os.remove

    def remove(path, **kwargs):
        if path.startswith(cfg.branding_dir):
            raise PermissionError(errno.EACCES, "Permission denied")
        real_remove(path, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(os, "remove", remove)
        admin_client.delete(f"/api/galleries/{g}")
        trash_task.sweep()
    assert len(_public(cfg.branding_dir)) == 1 and _trashed() == set()
    trash_task.sweep()
    assert _public(cfg.branding_dir) == set() and len(_trashed()) == 1


def test_a_batch_that_cannot_be_erased_is_not_reported_as_erased(monkeypatch, caplog):
    expired = _batch(31)
    monkeypatch.setattr(shutil, "rmtree", lambda *a, **k: None)
    assert trash.purge_expired() == 0
    assert expired in caplog.text


def test_full_sweeps_come_once_a_day(monkeypatch):
    """Not more often: listing the trash wakes up a sleeping media disk."""
    sweeps: list[bool] = []

    async def two_days() -> None:
        stop = asyncio.Event()
        monkeypatch.setattr(trash_task, "_INTERVAL_S", 0)
        monkeypatch.setattr(
            trash_task, "submit_sweep", lambda *, full=False: (sweeps.append(full), len(sweeps) < 48 or stop.set())
        )
        await trash_task.run_periodic(stop)

    asyncio.run(two_days())
    assert [n for n, full in enumerate(sweeps, 1) if full] == [24, 48]


def test_a_full_sweep_that_fails_is_made_up_for(admin_client, db, monkeypatch):
    g = make_gallery(admin_client, "G")["id"]
    photo = upload(admin_client, g)
    row = db.get(Image, photo)
    row.deleted_at = row.files_trashed_at = datetime.now(timezone.utc)
    db.commit()
    with monkeypatch.context() as m:
        m.setattr(trash_task, "_sweep", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("database is locked")))
        trash_task.sweep(full=True)
    trash_task.sweep()
    assert _public() == set()
