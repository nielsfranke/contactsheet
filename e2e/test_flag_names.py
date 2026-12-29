# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The photographer's own names for the color flags, typed into the settings and shown everywhere:

* every request carries all four names, so one that fails or is slow must not cost the others;
* "Saved" means all of it is, and until then closing the page asks;
* a name of 40 characters without a space makes no page wider, and the legend in the photo viewer
  leaves room for the photo."""

import io
import time

import pytest
from PIL import Image

# The session backend is shared: whichever test runs first creates this admin, the others log in.
LOGIN = {"username": "e2e_admin", "password": "e2e-supersecret-123"}
SETTINGS = "**/api/admin/settings"
LONG = "W" * 40


@pytest.fixture(scope="module")
def session(playwright, frontend_url):
    """One login for all tests here: the backend allows ten a minute, over the whole suite."""
    api = playwright.request.new_context(base_url=frontend_url)
    if not api.get("/api/setup/status").json()["setup_complete"]:
        assert api.post("/api/setup", data=LOGIN).ok
    assert api.post("/api/auth/login", data=LOGIN).ok
    state = api.storage_state()
    api.dispose()
    return state


@pytest.fixture
def desk(browser, session, frontend_url):
    """The photographer's browser, logged in, with the built-in names before and after."""
    context = browser.new_context(locale="en-US", storage_state=session)
    api = context.request

    def settings(**patch):
        r = api.patch(f"{frontend_url}/api/admin/settings", data=patch)
        assert r.ok, r.text()
        return r.json()

    settings(flag_labels=None, rating_mode="flags", flag_legend_enabled=False)
    yield context, settings
    settings(flag_labels=None, rating_mode="flags", flag_legend_enabled=False)
    context.close()


def _editor(context, frontend_url):
    page = context.new_page()
    page.goto(f"{frontend_url}/admin/settings/gallery-defaults")
    page.get_by_role("textbox", name="Green").wait_for(timeout=60_000)
    return page


def _type(page, color: str, name: str) -> None:
    page.get_by_role("textbox", name=color).fill(name)
    page.keyboard.press("Tab")


def _hold_patches(page) -> list:
    held: list = []
    page.route(SETTINGS, lambda route: held.append(route) if route.request.method == "PATCH" else route.continue_())
    return held


def _next(page, held: list, count: int):
    for _ in range(100):
        if len(held) >= count:
            return held[count - 1]
        page.wait_for_timeout(50)
    raise AssertionError(f"request {count} never came")


def _processed(api, gallery_url: str) -> dict:
    """The gallery's one photo, once it has its previews."""
    for _ in range(60):
        image = api.get(f"{gallery_url}/images").json()[0]
        if image["processing_status"] == "done":
            return image
        time.sleep(0.5)
    raise AssertionError("photo never finished processing")


def test_a_failed_save_costs_no_name(desk, frontend_url):
    context, settings = desk
    page = _editor(context, frontend_url)
    held = _hold_patches(page)
    _type(page, "Green", "Deliver")
    _type(page, "Red", "Out")
    first = _next(page, held, 1)
    page.get_by_role("textbox", name="Yellow").press_sequentially("Ask")
    first.fulfill(status=502, body="")
    second = _next(page, held, 2)
    # Still in the middle of the third name: neither its text nor the focus may go.
    page.keyboard.type(" me")
    assert page.get_by_role("textbox", name="Yellow").input_value() == "Ask me"
    second.continue_()
    page.keyboard.press("Tab")
    _next(page, held, 3).continue_()
    page.get_by_text("Saved", exact=True).wait_for()
    assert settings()["flag_labels"] == {"green": "Deliver", "red": "Out", "yellow": "Ask me"}


def test_names_the_server_refused_stay_and_can_be_sent_again(desk, frontend_url):
    context, settings = desk
    page = _editor(context, frontend_url)
    held = _hold_patches(page)
    _type(page, "Green", "Deliver")
    _type(page, "Red", "Out")
    _next(page, held, 1).fulfill(status=502, body="")
    _next(page, held, 2).fulfill(status=502, body="")
    page.get_by_text("Not saved yet.").wait_for()
    assert page.get_by_role("textbox", name="Green").input_value() == "Deliver"
    assert page.get_by_role("textbox", name="Red").input_value() == "Out"
    assert settings()["flag_labels"] is None
    page.get_by_role("button", name="Try again").click()
    _next(page, held, 3).continue_()
    page.get_by_text("Saved", exact=True).wait_for()
    assert page.get_by_text("Not saved yet.").count() == 0
    assert settings()["flag_labels"] == {"green": "Deliver", "red": "Out"}


def test_the_same_name_typed_again_is_a_new_one(desk, frontend_url):
    context, settings = desk
    page = _editor(context, frontend_url)
    held = _hold_patches(page)
    _type(page, "Green", "First")
    _type(page, "Green", "Second")
    green = page.get_by_role("textbox", name="Green")
    green.fill("First")
    _next(page, held, 1).continue_()
    _next(page, held, 2).continue_()
    page.get_by_text("Saved", exact=True).wait_for()
    assert green.input_value() == "First"
    page.keyboard.press("Tab")
    _next(page, held, 3).continue_()
    page.get_by_text("Saving", exact=False).wait_for(state="detached")
    assert settings()["flag_labels"] == {"green": "First"}


def test_a_refused_name_outlasts_other_settings_and_pages(desk, frontend_url):
    context, settings = desk
    page = _editor(context, frontend_url)
    held = _hold_patches(page)
    _type(page, "Green", "Deliver")
    _next(page, held, 1).fulfill(status=502, body="")
    page.get_by_text("Not saved yet.").wait_for()
    page.get_by_role("switch", name="Legend above the photos").click()
    with page.expect_response(SETTINGS):
        _next(page, held, 2).continue_()
    page.get_by_text("Couldn't save").wait_for()
    assert page.get_by_text("Saved", exact=True).count() == 0
    # To another page of the settings and back, without a reload.
    page.get_by_role("link", name="Branding").click()
    page.wait_for_url("**/settings/branding")
    page.get_by_role("link", name="Gallery defaults").click()
    page.get_by_role("button", name="Try again").wait_for()
    assert page.get_by_role("textbox", name="Green").input_value() == "Deliver"
    page.get_by_role("button", name="Try again").click()
    _next(page, held, 3).continue_()
    page.get_by_text("Saved", exact=True).wait_for()
    assert settings()["flag_labels"] == {"green": "Deliver"}


def test_saved_means_all_of_it(desk, frontend_url):
    context, settings = desk
    page = _editor(context, frontend_url)
    held = _hold_patches(page)
    for color, name in (("Green", "One"), ("Red", "Two"), ("Yellow", "Three")):
        _type(page, color, name)
    _next(page, held, 1).continue_()
    _next(page, held, 2)
    page.wait_for_timeout(300)
    assert page.get_by_text("Saved", exact=True).count() == 0
    asked: list[str] = []
    page.once("dialog", lambda d: (asked.append(d.type), d.dismiss()))
    page.close(run_before_unload=True)
    page.wait_for_timeout(500)
    assert asked == ["beforeunload"]
    held[1].continue_()
    _next(page, held, 3).continue_()
    page.get_by_text("Saved", exact=True).wait_for()
    assert settings()["flag_labels"] == {"green": "One", "red": "Two", "yellow": "Three"}


def test_four_names_typed_in_a_rush(desk, frontend_url):
    context, settings = desk
    page = _editor(context, frontend_url)
    names = {"green": "A", "red": "B", "yellow": "C", "blue": "D"}
    for color, name in names.items():
        _type(page, color.capitalize(), name)
    # Not by "Saved": it may still be the one for the first three.
    for _ in range(100):
        if settings()["flag_labels"] == names:
            break
        page.wait_for_timeout(50)
    assert settings()["flag_labels"] == names


def test_the_legend_above_the_photos_is_a_choice(desk, frontend_url):
    context, settings = desk
    api = context.request
    gallery = api.post(f"{frontend_url}/api/galleries", data={"name": "Legend", "mode": "collaboration"}).json()
    url = f"{frontend_url}/api/galleries/{gallery['id']}"
    assert api.patch(url, data={"color_flags_enabled": True}).ok
    buf = io.BytesIO()
    Image.new("RGB", (48, 48), (90, 110, 200)).save(buf, "PNG")
    photo = {"name": "shot.png", "mimeType": "image/png", "buffer": buf.getvalue()}
    assert api.post(f"{url}/images", multipart={"files": photo}).ok

    _processed(api, url)

    client = context.new_page()
    client.goto(f"{frontend_url}/g/{gallery['share_token']}")
    client.get_by_role("button", name="shot.png").wait_for()
    assert client.get_by_role("list", name="What the colors mean").count() == 0
    page = _editor(context, frontend_url)
    page.get_by_role("switch", name="Legend above the photos").click()
    page.get_by_text("Saved", exact=True).wait_for()
    client.reload()
    client.get_by_role("list", name="What the colors mean").wait_for()


def test_long_names_fit_and_leave_room_for_the_photo(desk, browser, frontend_url):
    context, settings = desk
    api = context.request
    settings(flag_labels={c: LONG for c in ("green", "red", "yellow", "blue")}, rating_mode="both", flag_legend_enabled=True)
    gallery = api.post(f"{frontend_url}/api/galleries", data={"name": "Long names", "mode": "collaboration"}).json()
    url = f"{frontend_url}/api/galleries/{gallery['id']}"
    assert api.patch(url, data={"color_flags_enabled": True, "likes_enabled": True}).ok
    buf = io.BytesIO()
    Image.new("RGB", (900, 600), (90, 110, 200)).save(buf, "PNG")
    photo = {"name": "shot.png", "mimeType": "image/png", "buffer": buf.getvalue()}
    assert api.post(f"{url}/images", multipart={"files": photo}).ok
    image = _processed(api, url)
    assert api.post(f"{frontend_url}/api/public/g/{gallery['share_token']}/images/{image['id']}/flag", data={"flag": "green"}).ok

    phone = browser.new_context(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True, locale="en-US")
    try:
        page = phone.new_page()
        page.goto(f"{frontend_url}/g/{gallery['share_token']}")
        page.get_by_role("list", name="What the colors mean").wait_for()
        page.get_by_role("button", name="Filter & sort").tap()
        sheet = page.get_by_role("dialog")
        assert sheet.get_by_role("button", name=LONG).count() == 4
        assert sheet.evaluate("el => el.scrollWidth <= el.clientWidth")
        sheet.get_by_label("Group").select_option("flag")
        sheet.get_by_role("button", name="Done").first.tap()
        page.get_by_role("heading", name=LONG).wait_for()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

        page.set_viewport_size({"width": 568, "height": 320})
        page.get_by_role("button", name="shot.png").tap()
        viewer = page.get_by_role("dialog")
        viewer.get_by_role("button", name="What the colors mean").tap()
        viewer.get_by_role("list", name="What the colors mean").wait_for()
        # The comments make room for the legend, and come back.
        viewer.get_by_role("button", name="Comments").tap()
        viewer.get_by_role("list", name="What the colors mean").wait_for(state="detached")
        if not viewer.get_by_role("textbox").first.is_visible():
            viewer.get_by_role("button", name="Comments").tap()
        viewer.get_by_role("textbox").first.wait_for()
        viewer.get_by_role("button", name="What the colors mean").tap()
        viewer.get_by_role("textbox").first.wait_for(state="hidden")
        page.wait_for_timeout(400)
        height = viewer.get_by_role("img", name="shot.png").first.bounding_box()["height"]
        assert height >= 60, height
    finally:
        phone.close()
