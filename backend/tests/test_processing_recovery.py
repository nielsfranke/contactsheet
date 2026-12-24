# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The rendition worker: resuming after a restart, a photo that changes while it is being rendered,
and pictures with more than 8 bits per grey value."""

import io
import os
import shutil

import pytest
from PIL import Image as PilImage

from app.config import settings as cfg
from app.models.image import Image
from app.repositories import image_repo
from app.tasks import image_processing

from .helpers import add_image, files_below, make_gallery, png_bytes, stored_name, upload

RENDITIONS = ("thumb", "small", "medium")


@pytest.fixture
def inline_worker(monkeypatch):
    """The worker queues further work itself; run that inline, too."""
    monkeypatch.setattr(image_processing, "submit_image_processing", image_processing.process_image)


def _pending(gallery_id: str, *, attempts=0, with_file=True, **kwargs) -> str:
    """A photo as an interrupted upload leaves it: row and original are there, previews are not."""
    image_id = add_image(gallery_id, status="pending", **kwargs)
    if with_file:
        path = os.path.join(cfg.upload_dir, gallery_id, "original", stored_name(image_id))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(png_bytes())
    from app.database import SessionLocal
    with SessionLocal() as db:
        db.get(Image, image_id).processing_attempts = attempts
        db.commit()
    return image_id


def _status(db, image_id: str) -> str:
    db.expire_all()
    return db.get(Image, image_id).processing_status


def _renditions(gallery_id: str, image_id: str) -> list[str]:
    name = stored_name(image_id)
    return [v for v in RENDITIONS if os.path.exists(os.path.join(cfg.upload_dir, gallery_id, v, name))]


# --- resuming ------------------------------------------------------------------------------------

def test_interrupted_photos_are_rendered_after_a_restart(admin_client, db, inline_worker):
    """They used to be marked as failed, and there was no way to get them going again."""
    g = make_gallery(admin_client, "G")
    waiting, started = _pending(g["id"]), _pending(g["id"], attempts=2)
    assert image_processing.requeue_pending() == 2
    for image_id in (waiting, started):
        assert _status(db, image_id) == "done"
        assert _renditions(g["id"], image_id) == list(RENDITIONS)
        assert db.get(Image, image_id).processing_attempts == 0


def test_a_photo_that_keeps_crashing_the_process_is_given_up(admin_client, db, monkeypatch):
    g = make_gallery(admin_client, "G")
    image_id = _pending(g["id"])
    queued = []
    monkeypatch.setattr(image_processing, "submit_image_processing", lambda *a: queued.append(a))

    def killed(*_a):
        raise SystemExit  # not an Exception: like a killed process, nothing records the outcome

    monkeypatch.setattr(image_processing, "_open_source", killed)
    for _ in range(image_processing.MAX_PROCESSING_ATTEMPTS):
        assert image_processing.requeue_pending() == 1
        with pytest.raises(SystemExit):
            image_processing.process_image(*queued.pop())
        assert _status(db, image_id) == "pending"
    assert image_processing.requeue_pending() == 0
    assert _status(db, image_id) == "error"


def test_deleted_photos_and_videos_are_not_resumed(admin_client):
    g, dead = make_gallery(admin_client, "G"), make_gallery(admin_client, "Dead")
    admin_client.delete(f"/api/images/{_pending(g['id'])}")
    _pending(dead["id"])
    admin_client.delete(f"/api/galleries/{dead['id']}")
    add_image(g["id"], status="pending", is_video=True)
    assert image_processing.requeue_pending() == 0


def test_reprocess_brings_a_failed_photo_back(admin_client, db):
    g = make_gallery(admin_client, "G")
    image_id = _pending(g["id"], attempts=3)
    db.get(Image, image_id).processing_status = "error"
    db.commit()
    r = admin_client.post(f"/api/images/{image_id}/reprocess")
    assert r.status_code == 200, r.text
    assert r.json()["processing_status"] == "done" and r.json()["thumb_url"]
    assert _renditions(g["id"], image_id) == list(RENDITIONS)


def test_reprocess_needs_the_admin_and_a_photo(admin_client, client):
    from fastapi.testclient import TestClient
    from app.main import app

    g = make_gallery(admin_client, "G")
    image_id = upload(admin_client, g["id"])
    assert TestClient(app).post(f"/api/images/{image_id}/reprocess").status_code == 401
    assert admin_client.post("/api/images/nope/reprocess").status_code == 404


def test_reprocess_reports_a_photo_that_fails_again(admin_client):
    g = make_gallery(admin_client, "G")
    image_id = add_image(g["id"], status="error")  # no original on disk
    r = admin_client.post(f"/api/images/{image_id}/reprocess")
    assert r.status_code == 200 and r.json()["processing_status"] == "error"


# --- changes while rendering ---------------------------------------------------------------------

@pytest.fixture
def during_rendering(monkeypatch):
    """Run something at the moment the last rendition of the next photo has just been written."""
    real_save = image_processing._save_resized

    def arrange(action):
        count = 0

        def save(*args, **kwargs):
            nonlocal count
            real_save(*args, **kwargs)
            count += 1
            if count == len(RENDITIONS):
                monkeypatch.setattr(image_processing, "_save_resized", real_save)
                action()

        monkeypatch.setattr(image_processing, "_save_resized", save)

    return arrange


def test_photo_moved_while_rendering_gets_its_previews_at_the_new_place(
    admin_client, db, inline_worker, during_rendering
):
    a, b = make_gallery(admin_client, "A"), make_gallery(admin_client, "B")
    image_id = _pending(a["id"])
    name = stored_name(image_id)

    def move_original_only():
        # The files as they were when the move listed them, i.e. before the previews were written.
        os.makedirs(os.path.join(cfg.upload_dir, b["id"], "original"))
        shutil.move(os.path.join(cfg.upload_dir, a["id"], "original", name),
                    os.path.join(cfg.upload_dir, b["id"], "original", name))
        image = image_repo.get_by_id(db, image_id)
        image_repo.update_fields(db, image, gallery_id=b["id"])

    during_rendering(move_original_only)
    image_processing.process_image(image_id, a["id"], name)
    assert _status(db, image_id) == "done"
    assert _renditions(b["id"], image_id) == list(RENDITIONS)
    assert _renditions(a["id"], image_id) == []


def test_photo_replaced_while_rendering_keeps_the_new_result(admin_client, db, during_rendering):
    """The slow old file used to overwrite size and metadata of the new one."""
    g = make_gallery(admin_client, "G")
    image_id = _pending(g["id"], filename="a.png")
    old = stored_name(image_id)

    def replace():
        r = admin_client.post(
            f"/api/galleries/{g['id']}/images",
            files=[("files", ("a.png", png_bytes(size=(40, 30)), "image/png"))],
            data={"duplicate_actions": '{"a.png": "replace"}'},
        )
        assert r.status_code == 201 and r.json()[0]["id"] == image_id

    during_rendering(replace)
    image_processing.process_image(image_id, g["id"], old)
    assert _status(db, image_id) == "done"
    image = db.get(Image, image_id)
    assert (image.width, image.height) == (40, 30)
    assert files_below(cfg.upload_dir) == {
        f"{g['id']}/{v}/{image.stored_filename}" for v in ("original", *RENDITIONS)
    }


def test_photo_deleted_while_rendering_leaves_no_public_previews(admin_client, during_rendering):
    g = make_gallery(admin_client, "G")
    image_id = _pending(g["id"])
    during_rendering(lambda: admin_client.delete(f"/api/images/{image_id}"))
    image_processing.process_image(image_id, g["id"], stored_name(image_id))
    assert files_below(os.path.join(cfg.upload_dir, g["id"])) == set()


def test_failure_of_a_replaced_file_does_not_mark_the_new_one(admin_client, db):
    g = make_gallery(admin_client, "G")
    image_id = upload(admin_client, g["id"])
    image_repo.set_processing_error(db, image_id, "the-previous-file.jpg")
    assert _status(db, image_id) == "done"


# --- 16-bit grey ---------------------------------------------------------------------------------

def _gradient(mode: str) -> PilImage.Image:
    """Black on the left to white on the right, 256 px wide, in a high bit depth mode."""
    ramp = PilImage.linear_gradient("L").rotate(90)  # 0..255 from left to right
    if mode == "F":
        return ramp.convert("F").point(lambda v: v / 255 + 0)
    scaled = ramp.convert("I").point(lambda v: v * 257)
    return scaled if mode == "I" else scaled.convert(mode)


@pytest.mark.parametrize("mode,fmt", [("I;16", "PNG"), ("I;16", "TIFF"), ("I", "TIFF"), ("F", "TIFF")])
def test_high_bit_depth_grey_keeps_its_tones(admin_client, mode, fmt):
    """Everything brighter than 255 of 65535 used to turn white, so the preview was a blank page."""
    buf = io.BytesIO()
    _gradient(mode).save(buf, fmt)
    g = make_gallery(admin_client, "Scans")
    image_id = upload(admin_client, g["id"], f"scan.{fmt.lower()}", buf.getvalue())
    path = os.path.join(cfg.upload_dir, g["id"], "medium", stored_name(image_id))
    with PilImage.open(path) as img:
        left, middle, right = (img.convert("L").getpixel((x, 128)) for x in (5, 128, 250))
    assert left < 15 and 115 < middle < 141 and right > 240


def test_dark_32bit_grey_is_not_stretched():
    """Values far below the limit are a dark picture, not one to brighten up."""
    img = PilImage.new("I", (4, 4), 65535 // 4)
    assert image_processing._flatten_to_rgb(img).getpixel((0, 0)) == (64, 64, 64)
