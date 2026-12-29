# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""What a client picks has to arrive exactly as picked, because nobody would notice if it didn't:

* a flag set while the connection is down belongs to the photo it was set on, not to the one that
  is open when the connection comes back;
* on a slow line the marks of several photos travel side by side, count for the filter at once, and
  keep the page from being closed unasked until they are stored;
* the notice about that, which can stay for minutes, doesn't lie on the buttons for the next mark;
* a double click on a flag sets it, once, and "flag, next photo, flag" sets both, however fast;
* a comment the server didn't take is not lost because the client has paged on;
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


def _stored_flags(admin, gallery: dict, expected: dict[str, str]) -> dict[str, str]:
    """The flags by filename as soon as they are as expected, or as they are after 20 seconds."""
    flags: dict[str, str] = {}
    for _ in range(40):
        flags = {img["original_filename"]: img["color_flag"] for img in _images(admin, gallery)}
        if flags == expected:
            break
        time.sleep(0.5)
    return flags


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

    expected = {"shot-0.png": "green", "shot-1.png": "none", "shot-2.png": "none"}
    assert _stored_flags(admin, gallery, expected) == expected


def test_marks_on_a_slow_line_count_at_once_and_guard_the_page(page, admin, frontend_url):
    gallery, _ = _review_gallery(admin, "Slow line")
    page.goto(f"{frontend_url}/g/{gallery['share_token']}")
    on_their_way = []
    page.route("**/flag", lambda route: on_their_way.append(route))
    for name in ("shot-0.png", "shot-2.png"):
        tile = page.locator("div.group", has=page.locator(f"img[alt='{name}']"))
        tile.hover()
        tile.get_by_role("button", name="Select", exact=True).click()
    page.wait_for_function("document.querySelectorAll('div.group [aria-pressed=true]').length === 2")
    assert len(on_their_way) == 2, "the second photo waited for the answer to the first"

    page.locator("button[aria-label='Select'][aria-pressed]").first.click()  # the filter above the photos
    page.get_by_role("button", name="Download 2 files").wait_for()
    assert page.locator("div.group img").count() == 2

    asked = []
    page.on("dialog", lambda dialog: (asked.append(dialog.type), dialog.dismiss()))
    page.close(run_before_unload=True)
    page.wait_for_timeout(500)
    assert asked == ["beforeunload"] and not page.is_closed()

    for route in on_their_way:
        route.continue_()
    expected = {"shot-0.png": "green", "shot-1.png": "none", "shot-2.png": "green"}
    assert _stored_flags(admin, gallery, expected) == expected
    with page.expect_event("close"):
        page.close(run_before_unload=True)
    assert asked == ["beforeunload"]


def test_the_still_saving_notice_covers_no_button(page, admin, frontend_url):
    gallery, _ = _review_gallery(admin, "Still saving")
    page.set_viewport_size({"width": 390, "height": 800})
    page.goto(f"{frontend_url}/g/{gallery['share_token']}")
    held_back = []
    page.route("**/flag", lambda route: held_back.append(route))
    page.locator("img[alt='shot-0.png']").first.click()
    page.get_by_role("dialog", name="shot-0.png").get_by_role("button", name="Select", exact=True).click()
    notice = page.get_by_role("status").get_by_text("Still saving")
    notice.wait_for()
    page.keyboard.press("ArrowRight")
    viewer = page.get_by_role("dialog", name="shot-1.png")
    for name in ("Unflagged", "Reject", "Maybe", "Select", "Favourite", "Comments", "Close"):
        button = viewer.get_by_role("button", name=name, exact=True)
        if button.count():
            button.click(trial=True, timeout=5000)  # fails if something else would get the click

    for route in held_back:
        route.continue_()
    notice.wait_for(state="hidden")


def test_a_double_click_sets_the_flag_once_and_paging_on_starts_over(page, admin, frontend_url):
    gallery, _ = _review_gallery(admin, "Double click")
    page.goto(f"{frontend_url}/g/{gallery['share_token']}")
    page.locator("img[alt='shot-0.png']").first.click()
    select = page.get_by_role("dialog", name="shot-0.png").get_by_role("button", name="Select", exact=True)
    select.dblclick(delay=60)  # a hand's pace: the page shows the first click before the second comes
    page.wait_for_timeout(700)
    assert select.get_attribute("aria-pressed") == "true"
    page.keyboard.press("ArrowRight")
    for name in ("shot-1.png", "shot-2.png"):
        page.get_by_role("dialog", name=name).get_by_role("button", name="Select", exact=True).click()
        page.keyboard.press("ArrowRight")
    expected = {"shot-0.png": "green", "shot-1.png": "green", "shot-2.png": "green"}
    assert _stored_flags(admin, gallery, expected) == expected


def test_a_comment_that_fails_after_paging_on_can_be_sent_again(page, admin, frontend_url):
    gallery, ids = _review_gallery(admin, "Failed comment")
    page.goto(f"{frontend_url}/g/{gallery['share_token']}")
    page.locator("img[alt='shot-0.png']").first.click()
    viewer = page.get_by_role("dialog", name="shot-0.png")
    viewer.get_by_role("button", name="Comments").click()
    viewer.get_by_placeholder("Your name").fill("Ann")
    viewer.get_by_placeholder("Add a comment…").fill("Please crop this one")
    posts = []
    page.route("**/comments", lambda route: posts.append(route) if route.request.method == "POST" else route.continue_())
    viewer.get_by_role("button", name="Post").click()
    viewer.get_by_role("button", name="Next").click()
    page.get_by_role("dialog", name="shot-1.png").wait_for()
    posts.pop().fulfill(status=502)
    page.unroute("**/comments")

    message = page.locator("[data-sonner-toast]", has_text="Please crop this one")
    message.get_by_role("button", name="Send again").click()
    comments = {name: [] for name in ids}
    for _ in range(40):
        for name, image_id in ids.items():
            found = admin.get(f"/api/galleries/{gallery['id']}/images/{image_id}/comments").json()
            comments[name] = [(c["author_name"], c["text"]) for c in found]
        if any(comments.values()):
            break
        time.sleep(0.5)
    assert comments == {"shot-0.png": [("Ann", "Please crop this one")], "shot-1.png": [], "shot-2.png": []}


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


def test_a_client_on_a_phone_reads_what_the_colors_mean(browser, admin, frontend_url):
    """The names are tooltips on the buttons, and a phone has no hover."""
    gallery, _ = _review_gallery(admin, "Legend")
    labels = {"green": "Selected for delivery", "blue": "Retouch, please"}
    assert admin.patch("/api/admin/settings", data={"flag_labels": labels, "flag_legend_enabled": True}).ok
    phone = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True, locale="en-US")
    try:
        page = phone.new_page()
        page.goto(f"{frontend_url}/g/{gallery['share_token']}")
        above_photos = page.get_by_role("list", name="What the colors mean")
        # Own names where there are some, the built-in ones for the rest.
        for name in ("Selected for delivery", "Reject", "Maybe", "Retouch, please"):
            above_photos.get_by_text(name).wait_for()
        page.get_by_role("button", name="shot-0.png").tap()
        viewer = page.get_by_role("dialog")
        assert viewer.get_by_role("button", name="Selected for delivery").is_visible()
        viewer.get_by_role("button", name="What the colors mean").tap()
        viewer.get_by_role("list", name="What the colors mean").get_by_text("Retouch, please").wait_for()
    finally:
        phone.close()
        assert admin.patch("/api/admin/settings", data={"flag_labels": None, "flag_legend_enabled": False}).ok
