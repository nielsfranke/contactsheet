# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Where new photos end up in the manual order, and which photo becomes the automatic cover."""

import pytest

from app.models.image import Image

from .helpers import add_image, make_gallery, stored_name, upload


def _listing(client, gallery_id) -> list[str]:
    return [i["original_filename"] for i in client.get(f"/api/galleries/{gallery_id}/images").json()]


def test_new_photos_go_last_after_a_deletion(admin_client, db):
    """Counting the photos gave a position that was still in use once something had been deleted."""
    g = make_gallery(admin_client, "G")
    first, *_ = (upload(admin_client, g["id"], f"{n}.png") for n in "abc")
    admin_client.delete(f"/api/images/{first}")
    upload(admin_client, g["id"], "new.png")
    assert _listing(admin_client, g["id"]) == ["b.png", "c.png", "new.png"]
    positions = [i.sort_order for i in db.query(Image).filter_by(gallery_id=g["id"], deleted_at=None)]
    assert len(set(positions)) == 3


@pytest.mark.parametrize("operation", ["move", "copy"])
def test_transferred_photos_go_last(admin_client, operation):
    source, target = make_gallery(admin_client, "Source"), make_gallery(admin_client, "Target")
    ids = [upload(admin_client, source["id"], f"{n}.png") for n in "xy"]
    first, *_ = (upload(admin_client, target["id"], f"{n}.png") for n in "abc")
    admin_client.delete(f"/api/images/{first}")
    r = admin_client.post(
        f"/api/galleries/{source['id']}/images/transfer",
        json={"image_ids": ids, "target_gallery_id": target["id"], "operation": operation},
    )
    assert r.status_code == 200, r.text
    assert _listing(admin_client, target["id"]) == ["b.png", "c.png", "x.png", "y.png"]


def test_photos_on_the_same_position_keep_one_order(admin_client):
    """Galleries from older versions can hold such ties. Listing, cover and ZIP must agree on them."""
    g = make_gallery(admin_client, "G")
    names = [f"{n}.jpg" for n in range(6)]
    ids = [add_image(g["id"], filename=name, sort_order=0) for name in names]
    assert _listing(admin_client, g["id"]) == names
    cover = admin_client.get(f"/api/public/g/{g['share_token']}").json()["cover_image_url"]
    assert cover.endswith(stored_name(ids[0]))


def _covers(admin_client, gallery) -> tuple[str | None, str | None]:
    """The cover as the client sees it and as the admin overview shows it."""
    public = admin_client.get(f"/api/public/g/{gallery['share_token']}").json()["cover_image_url"]
    tree = admin_client.get("/api/galleries").json()
    return public, next(n for n in tree if n["id"] == gallery["id"])["cover_image_url"]


def test_auto_cover_skips_what_has_no_picture(admin_client):
    """A failed first photo or a video used to leave the whole gallery without a cover."""
    g = make_gallery(admin_client, "G")
    add_image(g["id"], sort_order=0, status="error")
    add_image(g["id"], sort_order=1, is_video=True)
    add_image(g["id"], sort_order=2, status="pending")
    assert _covers(admin_client, g) == (None, None)
    good = add_image(g["id"], sort_order=3)
    add_image(g["id"], sort_order=4)
    expected = f"/uploads/{g['id']}/thumb/{stored_name(good)}"
    assert _covers(admin_client, g) == (expected, expected)


def test_failed_pinned_cover_falls_back(admin_client, db):
    g = make_gallery(admin_client, "G")
    good = add_image(g["id"], sort_order=0)
    pinned = add_image(g["id"], sort_order=1)
    r = admin_client.patch(f"/api/galleries/{g['id']}", json={"cover_image_id": pinned})
    assert r.status_code == 200, r.text
    expected = f"/uploads/{g['id']}/thumb/{stored_name(pinned)}"
    assert _covers(admin_client, g) == (expected, expected)
    db.get(Image, pinned).processing_status = "error"
    db.commit()
    expected = f"/uploads/{g['id']}/thumb/{stored_name(good)}"
    assert _covers(admin_client, g) == (expected, expected)
