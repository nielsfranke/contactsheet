# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What a client picks has to arrive exactly as picked, because nobody would notice if it didn't:

* a flag set while the connection is down belongs to the photo it was set on, not to the one that
  is open when the connection comes back;
* "Download 2 files" with a collection open downloads those two, through the real chain of check,
  selection key and streamed ZIP."""

import io
import time
import zipfile

import pytest
from PIL import Image

# The session backend is shared: whichever test runs first creates this admin, the others log in.
ADMIN_USER = "e2e_admin"
ADMIN_PASS = "e2e-supersecret-123"


def _png(shade: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (48, 48), (shade, 110, 200)).save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture(scope="module")
def admin(playwright, frontend_url):
    """The photographer's side over HTTP, with cookies of its own: `page` stays a client's browser."""
    api = playwright.request.new_context(base_url=frontend_url)
    login = {"username": ADMIN_USER, "password": ADMIN_PASS}
    if not api.get("/api/setup/status").json()["setup_complete"]:
        assert api.post("/api/setup", data=login).ok
    assert api.post("/api/auth/login", data=login).ok
    yield api
    api.dispose()


def _review_gallery(admin, name: str) -> tuple[dict, dict[str, str]]:
    """A gallery with three processed photos, and their ids by filename."""
    r = admin.post("/api/galleries", data={"name": name, "mode": "collaboration"})
    assert r.ok, r.text()
    gallery = r.json()
    r = admin.patch(f"/api/galleries/{gallery['id']}", data={"color_flags_enabled": True, "sets_enabled": True})
    assert r.ok, r.text()
    for i in range(3):
        photo = {"name": f"shot-{i}.png", "mimeType": "image/png", "buffer": _png(60 * i)}
        r = admin.post(f"/api/galleries/{gallery['id']}/images", multipart={"files": photo})
        assert r.ok, r.text()
    for _ in range(60):
        images = _images(admin, gallery)
        if all(img["processing_status"] == "done" for img in images):
            return gallery, {img["original_filename"]: img["id"] for img in images}
        time.sleep(0.5)
    raise AssertionError("photos never finished processing")


def _images(admin, gallery: dict) -> list[dict]:
    return admin.get(f"/api/galleries/{gallery['id']}/images").json()


def test_a_flag_set_offline_stays_with_its_photo(page, admin, frontend_url):
    gallery, _ = _review_gallery(admin, "Flag offline")
    page.goto(f"{frontend_url}/g/{gallery['share_token']}")
    page.locator("img[alt='shot-0.png']").first.click()
    viewer = page.get_by_role("dialog", name="shot-0.png")

    page.context.set_offline(True)
    viewer.get_by_role("button", name="Select", exact=True).click()
    page.keyboard.press("ArrowRight")
    page.get_by_role("dialog", name="shot-1.png").wait_for()
    page.context.set_offline(False)

    flags: dict[str, str] = {}
    for _ in range(40):
        flags = {img["original_filename"]: img["color_flag"] for img in _images(admin, gallery)}
        if set(flags.values()) != {"none"}:
            break
        time.sleep(0.5)
    assert flags == {"shot-0.png": "green", "shot-1.png": "none", "shot-2.png": "none"}


def test_an_open_collection_is_what_gets_downloaded(page, admin, frontend_url):
    gallery, ids = _review_gallery(admin, "Download collection")
    r = admin.post(
        f"/api/galleries/{gallery['id']}/collections",
        data={"name": "Favourites", "image_ids": [ids["shot-0.png"], ids["shot-2.png"]]},
    )
    assert r.ok, r.text()

    page.goto(f"{frontend_url}/g/{gallery['share_token']}")
    page.get_by_role("button", name="Favourites").first.click()
    with page.expect_download() as download:
        page.get_by_role("button", name="Download 2 files").click()
    with zipfile.ZipFile(download.value.path()) as archive:
        assert sorted(archive.namelist()) == ["shot-0.png", "shot-2.png"]
