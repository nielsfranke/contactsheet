# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""File responses must not hold on to a database connection, and a ZIP selection of any size must
reach the server (it used to travel in the URL, which nginx cuts off at 8 KB)."""

import asyncio
import io
import json
import os
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import zip_selection
from app.config import settings as cfg
from app.database import engine
from app.main import app
from app.rate_limit import limiter
from app.zip_selection import ZipSelection

from .helpers import add_image, jpeg_bytes, make_gallery, stored_name, upload


@pytest.fixture(autouse=True)
def _no_remembered_selections():
    zip_selection._store.clear()
    zip_selection._held = 0


# --- connections ---------------------------------------------------------------------------------

def _get_raw(url: str, cookie: str = "") -> tuple[int, list[int]]:
    """GET through the bare ASGI interface. Returns the status and, for every part of the response
    going out, how many pooled database connections were in use at that moment."""
    path, _, query = url.partition("?")
    in_use: list[int] = []
    status: list[int] = []

    async def call():
        requested = False

        async def receive():
            nonlocal requested
            if requested:
                await asyncio.Event().wait()  # the client just keeps listening
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                status.append(message["status"])
            in_use.append(engine.pool.checkedout())

        await app({
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
            "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": query.encode(),
            "root_path": "", "headers": [(b"host", b"testserver"), (b"cookie", cookie.encode())],
            "client": ("127.0.0.1", 1), "server": ("testserver", 80), "state": {},
        }, receive, send)

    asyncio.run(call())
    return status[0], in_use


def test_no_file_response_holds_a_database_connection(admin_client):
    """A download runs as long as the visitor's line needs. If each one kept its connection, a few
    dozen guests saving their ZIP would leave none for the gallery pages of everybody else."""
    g = make_gallery(admin_client, "G")
    image_id = upload(admin_client, g["id"])
    admin_client.post(f"/api/galleries/{g['id']}/header-image", files={"file": ("h.jpg", jpeg_bytes(), "image/jpeg")})
    # An expiry date sends every file through the access-checked endpoints.
    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    admin_client.patch(f"/api/galleries/{g['id']}", json={"expires_at": future})
    job = admin_client.post(f"/api/galleries/{g['id']}/export/zip", json={}).json()
    backup = admin_client.post(
        "/api/admin/settings/backup", json={"scope": "metadata", "include_renditions": False}
    ).json()
    cookie = "; ".join(f"{k}={v}" for k, v in admin_client.cookies.items())

    public = f"/api/public/g/{g['share_token']}"
    for url in (
        f"{public}/zip/stream",
        f"{public}/images/{image_id}/original",
        f"{public}/images/{image_id}/medium",
        f"{public}/header-image",
        f"/api/galleries/{g['id']}/export/zip/{job['id']}/download",
        f"/api/admin/settings/backup/{backup['id']}/download",
        f"{public}/images",
    ):
        status, in_use = _get_raw(url, cookie)
        assert status == 200, url
        assert len(in_use) >= 2 and set(in_use) == {0}, url


def test_original_is_not_spooled_by_nginx(admin_client):
    g = make_gallery(admin_client, "G")
    image_id = upload(admin_client, g["id"])
    r = TestClient(app).get(f"/api/public/g/{g['share_token']}/images/{image_id}/original")
    assert r.status_code == 200 and r.headers["x-accel-buffering"] == "no"


# --- selections ----------------------------------------------------------------------------------

def _gallery_with_files(admin_client, count: int, **settings) -> tuple[dict, list[str]]:
    """A gallery whose photos exist as rows and original files, without going through the renderer."""
    g = make_gallery(admin_client, "Shoot", **settings)
    originals = os.path.join(cfg.upload_dir, g["id"], "original")
    os.makedirs(originals)
    ids = [add_image(g["id"], filename=f"{n:04}.jpg", sort_order=n) for n in range(count)]
    for image_id in ids:
        with open(os.path.join(originals, stored_name(image_id)), "wb") as f:
            f.write(image_id.encode())
    return g, ids


def _names(response) -> list[str]:
    assert response.status_code == 200, response.text
    assert int(response.headers["content-length"]) == len(response.content)
    with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
        return zf.namelist()


def _prepare(client, gallery, **body):
    return client.post(f"/api/public/g/{gallery['share_token']}/zip/check", json=body)


def _stream(client, gallery, selection: str, **params):
    return client.get(
        f"/api/public/g/{gallery['share_token']}/zip/stream", params={"selection": selection, **params}
    )


def test_a_large_selection_downloads(admin_client):
    g, ids = _gallery_with_files(admin_client, 260)
    pub = TestClient(app)
    r = _prepare(pub, g, images=ids[:250])
    assert r.status_code == 200, r.text
    assert len(",".join(ids[:250])) > 8192 > len(r.json()["selection"])
    assert _names(_stream(pub, g, r.json()["selection"])) == [f"{n:04}.jpg" for n in range(250)]


def test_whole_gallery_with_sub_galleries(admin_client):
    g, _ = _gallery_with_files(admin_client, 1)
    child = make_gallery(admin_client, "Child", parent_id=g["id"])
    upload(admin_client, child["id"], "c.png")
    pub = TestClient(app)
    everything = _prepare(pub, g, subs=[child["share_token"]]).json()["selection"]
    assert _names(_stream(pub, g, everything)) == ["Shoot/0000.jpg", "Child/c.png"]
    just_this = _prepare(pub, g).json()["selection"]
    assert _names(_stream(pub, g, just_this)) == ["0000.jpg"]


def test_selection_is_decided_again_at_download_time(admin_client):
    """The key only remembers a wish. What left the gallery since then stays out, and a gallery
    that no longer offers downloads doesn't hand out anything."""
    g, ids = _gallery_with_files(admin_client, 3)
    pub = TestClient(app)
    key = _prepare(pub, g, images=ids).json()["selection"]
    admin_client.delete(f"/api/images/{ids[1]}")
    assert _names(_stream(pub, g, key)) == ["0000.jpg", "0002.jpg"]
    admin_client.patch(f"/api/galleries/{g['id']}", json={"downloads_enabled": False})
    assert _stream(pub, g, key).status_code == 403


def test_selection_keeps_foreign_photos_out(admin_client):
    g, ids = _gallery_with_files(admin_client, 2)
    other, other_ids = _gallery_with_files(admin_client, 1)
    pending = add_image(g["id"], moderation_status="pending", uploaded_by="Guest")
    pub = TestClient(app)
    key = _prepare(pub, g, images=[ids[0], other_ids[0], pending, "nonsense"]).json()["selection"]
    assert _names(_stream(pub, g, key)) == ["0000.jpg"]
    assert _prepare(pub, g, images=[other_ids[0], pending]).status_code == 400
    # A key belongs to one gallery.
    r = _stream(pub, other, key)
    assert r.status_code == 410 and r.json()["code"] == "zip_selection_expired"


def test_preparing_passes_the_same_gates_as_the_download(admin_client):
    g, ids = _gallery_with_files(admin_client, 1)
    pub = TestClient(app)
    assert _prepare(pub, g, images=[]).status_code == 400  # nothing selected is not "everything"
    empty = make_gallery(admin_client, "Empty")
    assert _prepare(pub, empty).status_code == 400
    admin_client.patch(f"/api/galleries/{g['id']}", json={"password": "secret"})
    assert _prepare(pub, g, images=ids).status_code == 401
    token = pub.post(f"/api/public/g/{g['share_token']}/auth", json={"password": "secret"}).json()["access_token"]
    r = pub.post(
        f"/api/public/g/{g['share_token']}/zip/check", json={"images": ids},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200
    key = r.json()["selection"]
    assert _stream(pub, g, key).status_code == 401  # the key is no substitute for the password
    assert _names(_stream(pub, g, key, token=token)) == ["0000.jpg"]


def test_selections_expire_and_stay_bounded(monkeypatch):
    a = ZipSelection("g", image_ids=frozenset({"1", "2"}))
    key = zip_selection.remember(a)
    assert zip_selection.remember(ZipSelection("g", image_ids=frozenset({"2", "1"}))) == key
    assert zip_selection.recall(key, "g") == a
    assert zip_selection.recall(key, "other") is None and zip_selection.recall("nope", "g") is None
    # "All photos" and "none of them" are different wishes.
    assert ZipSelection("g").key != ZipSelection("g", image_ids=frozenset()).key

    monkeypatch.setattr(zip_selection, "MAX_IDS", 10)
    newest = zip_selection.remember(ZipSelection("g", image_ids=frozenset(map(str, range(9)))))
    assert zip_selection.recall(key, "g") is None  # the oldest makes room
    assert zip_selection.recall(newest, "g") is not None
    assert zip_selection._held == 10

    monkeypatch.setattr(zip_selection, "TTL_S", 0)
    assert zip_selection.recall(newest, "g") is None


def test_zip_endpoints_are_rate_limited(admin_client):
    g, ids = _gallery_with_files(admin_client, 1)
    pub = TestClient(app)
    limiter.reset()
    limiter.enabled = True
    try:
        checks = [_prepare(pub, g, images=ids).status_code for _ in range(61)]
        streams = [pub.get(f"/api/public/g/{g['share_token']}/zip/stream").status_code for _ in range(61)]
    finally:
        limiter.enabled = False
        limiter.reset()
    assert checks == [200] * 60 + [429]
    assert streams == [200] * 60 + [429]


def test_watermarked_gallery_offers_no_zip(admin_client):
    g, ids = _gallery_with_files(admin_client, 1)
    ws = {"enabled": True, "mode": "text", "text": "© Studio"}
    admin_client.patch(f"/api/galleries/{g['id']}", json={"watermark_settings": json.dumps(ws)})
    assert _prepare(TestClient(app), g, images=ids).status_code == 403
