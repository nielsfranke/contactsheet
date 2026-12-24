# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Watermark settings validation + activation rules."""

import json
import os

import pytest
from pydantic import ValidationError

from app.config import settings
from app.schemas.watermark import WatermarkSettings

from .helpers import make_gallery


def test_defaults_are_inactive():
    ws = WatermarkSettings()
    assert ws.enabled is False and ws.is_active() is False


def test_text_mode_active_only_with_text():
    assert WatermarkSettings(enabled=True, mode="text", text="© Studio").is_active() is True
    assert WatermarkSettings(enabled=True, mode="text", text="   ").is_active() is False
    assert WatermarkSettings(enabled=True, mode="text", text=None).is_active() is False


def test_image_mode_active_only_with_filename():
    assert WatermarkSettings(enabled=True, mode="image", filename="wm.png").is_active() is True
    assert WatermarkSettings(enabled=True, mode="image", filename=None).is_active() is False


def test_disabled_is_never_active():
    assert WatermarkSettings(enabled=False, mode="text", text="x").is_active() is False


def test_opacity_bounds():
    with pytest.raises(ValidationError):
        WatermarkSettings(opacity=150)
    with pytest.raises(ValidationError):
        WatermarkSettings(opacity=-1)


def test_bad_color_rejected():
    with pytest.raises(ValidationError):
        WatermarkSettings(color="red")
    assert WatermarkSettings(color="#aabbcc").color == "#aabbcc"


def test_invalid_position_rejected():
    with pytest.raises(ValidationError):
        WatermarkSettings(position="middle")


def test_legacy_shape_stays_valid_and_inactive():
    # Old rows had only filename/opacity/size/position, no enabled/mode.
    ws = WatermarkSettings.model_validate({"filename": "old.png", "opacity": 40, "size": "large", "position": "center"})
    assert ws.enabled is False and ws.is_active() is False


def test_extra_keys_ignored():
    ws = WatermarkSettings.model_validate({"enabled": True, "mode": "text", "text": "x", "bogus": 1})
    assert ws.is_active() is True


# --- through the gallery update endpoint -----------------------------------------------------

def test_update_gallery_rejects_invalid_watermark_json(admin_client):
    g = make_gallery(admin_client, "G")
    r = admin_client.patch(f"/api/galleries/{g['id']}", json={"watermark_settings": "{not json"})
    assert r.status_code == 400


def test_update_gallery_normalizes_watermark(admin_client):
    g = make_gallery(admin_client, "G")
    payload = json.dumps({"enabled": True, "mode": "text", "text": "© Me", "opacity": 30})
    r = admin_client.patch(f"/api/galleries/{g['id']}", json={"watermark_settings": payload})
    assert r.status_code == 200
    stored = json.loads(r.json()["watermark_settings"])
    assert stored["enabled"] is True and stored["text"] == "© Me" and stored["opacity"] == 30


def test_update_gallery_rejects_out_of_range_watermark(admin_client):
    g = make_gallery(admin_client, "G")
    payload = json.dumps({"enabled": True, "mode": "text", "text": "x", "opacity": 999})
    assert admin_client.patch(f"/api/galleries/{g['id']}", json={"watermark_settings": payload}).status_code == 400


def test_settings_change_drops_composited_cache(admin_client):
    """The wm cache is keyed per settings-hash — superseded hashes must not linger on disk."""
    import os

    from app.config import settings

    g = make_gallery(admin_client, "WM")
    cache_dir = os.path.join(settings.upload_dir, g["id"], "thumb-wm")
    os.makedirs(cache_dir, exist_ok=True)
    stale = os.path.join(cache_dir, "img_deadbeef.jpg")
    open(stale, "wb").write(b"stale")

    ws = {"enabled": True, "mode": "text", "text": "© Studio"}
    r = admin_client.patch(f"/api/galleries/{g['id']}", json={"watermark_settings": json.dumps(ws)})
    assert r.status_code == 200
    assert not os.path.exists(stale)


def test_image_watermark_filename_is_confined_to_the_gallery_dir(tmp_path, monkeypatch):
    """`filename` comes from admin-controlled JSON; a `../` must never leave the gallery's dir."""
    import os
    from PIL import Image as _PIL
    from app.config import settings as cfg
    from app.services import watermark_service

    monkeypatch.setattr(cfg, "watermarks_dir", str(tmp_path))
    outside = tmp_path / "secret.png"
    _PIL.new("RGBA", (4, 4), (255, 0, 0, 255)).save(outside)
    base = _PIL.new("RGB", (32, 32), (0, 0, 0))
    ws = WatermarkSettings(filename="../secret.png", opacity=100, size="large")
    with pytest.raises(watermark_service.WatermarkUnavailable):  # refused, not followed
        watermark_service._apply_image_watermark(base, ws, "gid")
    assert not os.path.exists(tmp_path / "gid")


def test_active_text_watermark_changes_the_served_pixels(admin_client, db):
    """`is_active` is the only gate between clean previews and composited ones — prove the proxy
    actually serves different bytes than the file on disk when the watermark is on."""
    import os
    from app.config import settings as cfg
    from fastapi.testclient import TestClient
    from app.main import app
    from .helpers import png_bytes

    g = make_gallery(admin_client, "WM")
    r = admin_client.post(
        f"/api/galleries/{g['id']}/images",
        files=[("files", ("p.png", png_bytes(color=(200, 30, 30), size=(400, 300)), "image/png"))],
    )
    img = r.json()[0]
    from app.repositories import image_repo
    stored = image_repo.get_by_id(db, img["id"]).stored_filename
    on_disk = open(os.path.join(cfg.upload_dir, g["id"], "thumb", stored), "rb").read()

    ws = {"enabled": True, "mode": "text", "text": "© Studio", "opacity": 90, "size": "large", "position": "center"}
    admin_client.patch(f"/api/galleries/{g['id']}", json={"watermark_settings": json.dumps(ws)})
    pub = TestClient(app)
    listing = pub.get(f"/api/public/g/{g['share_token']}/images").json()[0]
    assert listing["thumb_url"].startswith("/api/public/") and listing["original_url"] is None
    served = pub.get(listing["thumb_url"])
    assert served.status_code == 200 and served.content != on_disk

    admin_client.patch(f"/api/galleries/{g['id']}", json={"watermark_settings": json.dumps({**ws, "enabled": False})})
    listing = pub.get(f"/api/public/g/{g['share_token']}/images").json()[0]
    assert listing["thumb_url"].startswith("/uploads/") and listing["original_url"]
    # The static mount (nginx in production) serves the untouched rendition.
    assert open(os.path.join(cfg.upload_dir, g["id"], "thumb", stored), "rb").read() == on_disk
    assert img["id"]


def test_delete_watermark_never_leaves_the_gallery_dir(tmp_path, monkeypatch):
    """`filename` is admin-editable JSON — deleting must not unlink an absolute or `..` path."""
    from app.config import settings
    from app.services import watermark_service

    monkeypatch.setattr(settings, "watermarks_dir", str(tmp_path / "wm"))
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    for bad in (str(victim), "../victim.txt", "../../victim.txt"):
        watermark_service.delete_watermark("g1", bad)
    assert victim.exists()

    own = tmp_path / "wm" / "g1" / "mark.png"
    own.parent.mkdir(parents=True)
    own.write_bytes(b"x")
    watermark_service.delete_watermark("g1", "mark.png")
    assert not own.exists()


def test_og_image_from_a_photo_is_watermarked(admin_client):
    """The link-preview fallback (no header/cover) is a gallery photo — on a watermarked gallery it
    must carry the mark, not be a clean 1200 px copy of what the gallery only shows marked."""
    from fastapi.testclient import TestClient
    from app.main import app
    from .helpers import png_bytes

    g = make_gallery(admin_client, "OG")
    admin_client.post(
        f"/api/galleries/{g['id']}/images",
        files=[("files", ("p.png", png_bytes(color=(200, 30, 30), size=(400, 300)), "image/png"))],
    )
    pub = TestClient(app)
    url = f"/api/public/g/{g['share_token']}/og-image"
    clean = pub.get(url)
    assert clean.status_code == 200

    ws = {"enabled": True, "mode": "text", "text": "© Studio", "opacity": 90, "size": "large", "position": "center"}
    admin_client.patch(f"/api/galleries/{g['id']}", json={"watermark_settings": json.dumps(ws)})
    marked = pub.get(url)
    assert marked.status_code == 200
    assert marked.content != clean.content
    assert marked.headers["etag"] != clean.headers["etag"]


# --- an active watermark that can't be applied -----------------------------------------------------

def _watermarked_gallery_with_lost_mark(admin_client):
    """Image watermark active, its file gone (e.g. restored from a backup without it)."""
    from .helpers import png_bytes, upload

    g = make_gallery(admin_client, "WM")
    image_id = upload(admin_client, g["id"], data=png_bytes(size=(400, 300)))
    r = admin_client.post(f"/api/galleries/{g['id']}/watermark", files={"file": ("w.png", png_bytes(), "image/png")})
    filename = r.json()["filename"]
    ws = {"enabled": True, "mode": "image", "filename": filename}
    admin_client.patch(f"/api/galleries/{g['id']}", json={"watermark_settings": json.dumps(ws)})
    os.remove(os.path.join(settings.watermarks_dir, g["id"], filename))
    return g, image_id


def test_missing_watermark_file_never_serves_the_clean_photo(admin_client):
    """The proxy used to fall back to the untouched picture, silently and for a day in every cache."""
    from fastapi.testclient import TestClient
    from app.main import app

    g, image_id = _watermarked_gallery_with_lost_mark(admin_client)
    pub = TestClient(app)
    for variant in ("thumb", "small", "medium"):
        r = pub.get(f"/api/public/g/{g['share_token']}/images/{image_id}/{variant}")
        assert r.status_code == 503 and r.json()["code"] == "watermark_unavailable"
        assert r.headers["cache-control"] == "no-store"
        assert not os.path.exists(os.path.join(settings.upload_dir, g["id"], f"{variant}-wm"))
    assert pub.get(f"/api/public/g/{g['share_token']}/og-image").status_code == 404

    # Back to normal as soon as the mark is there again.
    from .helpers import png_bytes
    admin_client.post(f"/api/galleries/{g['id']}/watermark", files={"file": ("w.png", png_bytes(), "image/png")})
    assert pub.get(f"/api/public/g/{g['share_token']}/images/{image_id}/thumb").status_code == 200


def test_unreadable_watermark_file_is_no_excuse_either(admin_client):
    from app.services import watermark_service
    from .helpers import jpeg_bytes

    folder = os.path.join(settings.watermarks_dir, "gid")
    os.makedirs(folder)
    with open(os.path.join(folder, "w.png"), "wb") as f:
        f.write(b"not an image")
    with pytest.raises(watermark_service.WatermarkUnavailable):
        watermark_service.apply_watermark(jpeg_bytes(), "gid", {"enabled": True, "mode": "image", "filename": "w.png"})


def test_wide_watermark_on_a_tiny_photo(admin_client):
    """The mark's height rounds to 0 there, which used to fail and serve the photo without it."""
    import io
    from PIL import Image as PILImage
    from app.services import watermark_service
    from .helpers import jpeg_bytes

    folder = os.path.join(settings.watermarks_dir, "gid")
    os.makedirs(folder)
    PILImage.new("RGBA", (400, 4), (255, 255, 255, 255)).save(os.path.join(folder, "w.png"))
    out = watermark_service.apply_watermark(
        jpeg_bytes(size=(20, 20)), "gid", {"enabled": True, "mode": "image", "filename": "w.png", "opacity": 100},
    )
    assert PILImage.open(io.BytesIO(out)).size == (20, 20)


# --- replaced photos -------------------------------------------------------------------------------

def test_replaced_photo_gets_new_addresses(admin_client):
    """Replace keeps the photo's id, and the proxy addresses photos by id. Browsers went on showing
    the old picture, and the cache of watermarked copies did so for good."""
    from fastapi.testclient import TestClient
    from app.main import app
    from .helpers import png_bytes, upload

    g = make_gallery(admin_client, "WM")
    ws = {"enabled": True, "mode": "text", "text": "© Studio", "size": "small"}
    admin_client.patch(f"/api/galleries/{g['id']}", json={"watermark_settings": json.dumps(ws)})
    image_id = upload(admin_client, g["id"], "p.png", png_bytes((200, 0, 0), size=(400, 300)))
    pub = TestClient(app)

    def look():
        [img] = pub.get(f"/api/public/g/{g['share_token']}/images").json()
        assert img["id"] == image_id
        cover = pub.get(f"/api/public/g/{g['share_token']}").json()["cover_image_url"]
        assert cover == img["thumb_url"]
        return img, pub.get(img["thumb_url"])

    before, old = look()
    again = pub.get(before["thumb_url"], headers={"If-None-Match": old.headers["etag"]})
    assert again.status_code == 304 and again.headers["etag"] == old.headers["etag"]
    assert "max-age" in again.headers["cache-control"]

    r = admin_client.post(
        f"/api/galleries/{g['id']}/images",
        files=[("files", ("p.png", png_bytes((0, 0, 200), size=(400, 300)), "image/png"))],
        data={"duplicate_actions": '{"p.png": "replace"}'},
    )
    assert r.status_code == 201
    after, new = look()
    for key in ("thumb_url", "small_url", "medium_url"):
        assert after[key] != before[key]
    assert new.headers["etag"] != old.headers["etag"] and new.content != old.content
    # A page still open with the old address gets the new picture, not a stale 304.
    assert pub.get(before["thumb_url"], headers={"If-None-Match": old.headers["etag"]}).content == new.content
    # The old copies are gone; the name must not give away the file on disk either.
    assert len(os.listdir(os.path.join(settings.upload_dir, g["id"], "thumb-wm"))) == 1
    from .helpers import stored_name
    assert stored_name(image_id).split(".")[0] not in after["thumb_url"]


def test_unversioned_cache_files_are_cleaned_up():
    from app.tasks import preview_upgrade

    folder = os.path.join(settings.upload_dir, "gid", "small-wm")
    os.makedirs(folder)
    for name in ("img-1_0123456789ab.jpg", "img-1_v234567890_0123456789ab.jpg"):
        open(os.path.join(folder, name), "wb").close()
    preview_upgrade._drop_unversioned_watermark_caches({"gid", "without-cache"})
    assert os.listdir(folder) == ["img-1_v234567890_0123456789ab.jpg"]
