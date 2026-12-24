# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""An upload request is all or nothing. One bad file used to fail the request with the files before it
already stored, so sending the batch again put them into the gallery twice."""

import os

import pytest
from fastapi.testclient import TestClient

from app.config import settings as cfg
from app.main import app
from app.storage.format_detect import detect_format

from .helpers import files_below, make_gallery, png_bytes, upload

PNG = ("image/png", png_bytes())
TEXT = ("text/plain", b"not a photo")


def _heic(brand=b"heic") -> bytes:
    return b"\x00\x00\x00\x18ftyp" + brand + b"\x00" * 16


def _send(client, url, *files, **data):
    return client.post(url, files=[("files", (name, body, mime)) for name, (mime, body) in files], data=data)


def _names(admin_client, gallery_id) -> list[str]:
    return [i["original_filename"] for i in admin_client.get(f"/api/galleries/{gallery_id}/images").json()]


def test_one_bad_file_leaves_nothing_behind_and_is_named(admin_client):
    g = make_gallery(admin_client, "G")
    url = f"/api/galleries/{g['id']}/images"
    r = _send(admin_client, url, ("a.png", PNG), ("notes.txt", TEXT), ("b.png", PNG), ("shoot/c.heic", ("", _heic())))
    assert r.status_code == 415
    body = r.json()
    assert body["code"] == "upload_unsupported_type"
    assert body["detail"].startswith("notes.txt: ")
    # By position too: two files of a folder upload can share a name.
    assert body["rejected"] == [
        {"index": 1, "file": "notes.txt", "code": "upload_unsupported_type"},
        {"index": 3, "file": "c.heic", "code": "upload_unsupported_type"},
    ]
    assert _names(admin_client, g["id"]) == [] and files_below(cfg.upload_dir) == set()

    # What a client does next: the same request without those two.
    assert _send(admin_client, url, ("a.png", PNG), ("b.png", PNG)).status_code == 201
    assert _names(admin_client, g["id"]) == ["a.png", "b.png"]


def test_too_large_file_is_named_as_well(admin_client, monkeypatch):
    monkeypatch.setattr(cfg, "max_upload_bytes", 500)
    g = make_gallery(admin_client, "G")
    big = ("image/png", png_bytes() + b"\x00" * 1000)
    r = _send(admin_client, f"/api/galleries/{g['id']}/images", ("ok.png", PNG), ("big.png", big))
    assert r.status_code == 413
    assert r.json()["rejected"] == [{"index": 1, "file": "big.png", "code": "upload_too_large"}]
    assert _names(admin_client, g["id"]) == []


def test_skipped_files_are_not_checked(admin_client):
    g = make_gallery(admin_client, "G")
    r = _send(
        admin_client, f"/api/galleries/{g['id']}/images",
        ("notes.txt", TEXT), ("a.png", PNG), duplicate_actions='{"notes.txt": "skip"}',
    )
    assert r.status_code == 201 and _names(admin_client, g["id"]) == ["a.png"]


def test_client_upload_is_all_or_nothing_too(admin_client):
    g = make_gallery(admin_client, "G", client_upload_enabled=True)
    admin_client.patch(f"/api/galleries/{g['id']}", json={"client_upload_enabled": True})
    url = f"/api/public/g/{g['share_token']}/images"
    pub = TestClient(app)
    r = _send(pub, url, ("a.png", PNG), ("clip.mp4", ("video/mp4", _heic(b"isom"))), ("notes.txt", TEXT))
    assert r.status_code == 415
    assert [(x["index"], x["code"]) for x in r.json()["rejected"]] == [
        (1, "client_upload_video"), (2, "client_upload_unsupported_type"),
    ]
    assert _names(admin_client, g["id"]) == []


def test_stored_bytes_are_the_sent_bytes(admin_client):
    g = make_gallery(admin_client, "G")
    data = png_bytes(size=(300, 200))
    upload(admin_client, g["id"], data=data)
    [name] = os.listdir(os.path.join(cfg.upload_dir, g["id"], "original"))
    with open(os.path.join(cfg.upload_dir, g["id"], "original", name), "rb") as f:
        assert f.read() == data


@pytest.mark.parametrize("brand", ["heic", "heix", "hevc", "mif1", "msf1", "avif", "avis"])
def test_heic_and_avif_are_no_videos(brand):
    """They share MP4's container and used to be stored as a video that never plays."""
    assert detect_format(_heic(brand.encode()), f"IMG_0001.{brand}") is None


@pytest.mark.parametrize("brand,key", [("isom", "mp4"), ("mp42", "mp4"), ("avc1", "mp4"), ("qt  ", "mov"), ("crx ", "raw")])
def test_real_videos_and_cr3_still_pass(brand, key):
    assert detect_format(_heic(brand.encode()), "clip.mp4").key == key
