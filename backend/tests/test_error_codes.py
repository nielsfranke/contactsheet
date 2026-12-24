# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Failures a client can see carry a code, and every code has a text in both languages. Without one
the page falls back to the server's own English, in the middle of a German gallery."""

import ast
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from tests.helpers import add_image, make_gallery

REPO = Path(__file__).resolve().parents[2]

# Shown by a screen with words of its own (the password form), or never sent to our own pages.
WITHOUT_TEXT = {"gallery_password_invalid", "upload_bad_duplicate_actions"}


def _strings(node: ast.AST) -> set[str]:
    return {n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)}


def _codes_in(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", None))
            if name in ("CodedHTTPException", "_coded"):
                given = [k.value for k in node.keywords if k.arg == "code"]
                position = 1 if name == "CodedHTTPException" else 0  # (status, code, …) / (code, …)
                for arg in given or node.args[position : position + 1]:
                    found |= _strings(arg)
        elif isinstance(node, ast.Dict):  # a body written by hand, e.g. in a middleware
            keys = {k.value: v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant)}
            if "code" in keys and "detail" in keys:
                found |= _strings(keys["code"])
    return found


@pytest.mark.parametrize("language", ["en", "de"])
def test_every_code_has_a_text(language):
    codes = set().union(*(_codes_in(ast.parse(p.read_text())) for p in (REPO / "backend/app").rglob("*.py")))
    assert {"gallery_expired", "maintenance", "backup_invalid"} <= codes, "the search itself is broken"
    texts = json.loads((REPO / f"frontend/messages/{language}.json").read_text())["errors"]
    assert codes - WITHOUT_TEXT - set(texts) == set()


def test_a_gallery_closed_meanwhile_says_so_with_a_code(admin_client):
    """The page is still open while the photographer switches things off."""
    gallery = make_gallery(admin_client, mode="collaboration")
    image_id = add_image(gallery["id"])
    client = TestClient(app)
    base = f"/api/public/g/{gallery['share_token']}"
    photo = f"{base}/images/{image_id}"

    def refusals() -> dict[str, tuple[int, str | None]]:
        answers = {
            "flag": client.post(f"{photo}/flag", json={"flag": "green"}),
            "rate": client.post(f"{photo}/rate", json={"rating": 3}),
            "like": client.post(f"{photo}/like", json={"reviewer": "Ann"}),
            "vote": client.put(f"{photo}/vote", json={"reviewer_name": "Ann", "color_flag": "green"}),
            "comment": client.post(f"{photo}/comments", json={"author_name": "Ann", "text": "Hi"}),
            "collection": client.post(f"{base}/collections", json={"name": "Best", "image_ids": [image_id]}),
            "download": client.post(f"{base}/zip/check", json={"images": [image_id]}),
        }
        return {what: (r.status_code, r.json().get("code")) for what, r in answers.items() if r.is_error}

    everything = {
        "color_flags_enabled": True, "likes_enabled": True, "enable_team_voting": True,
        "comments_enabled": True, "sets_enabled": True, "downloads_enabled": True,
    }
    assert admin_client.patch(f"/api/galleries/{gallery['id']}", json=everything).status_code == 200
    assert refusals() == {}

    off = {setting: False for setting in everything}
    assert admin_client.patch(f"/api/galleries/{gallery['id']}", json=off).status_code == 200
    assert refusals() == {
        "flag": (403, "flags_disabled"),
        "rate": (403, "flags_disabled"),
        "like": (403, "likes_disabled"),
        "vote": (400, "voting_disabled"),
        "comment": (403, "comments_disabled"),
        "collection": (403, "collections_disabled"),
        "download": (403, "downloads_disabled"),
    }

    showcase = {**everything, "mode": "presentation"}
    assert admin_client.patch(f"/api/galleries/{gallery['id']}", json=showcase).status_code == 200
    assert refusals() == {
        "flag": (400, "review_disabled"),
        "rate": (400, "review_disabled"),
        "like": (400, "review_disabled"),
        "vote": (400, "voting_disabled"),
        "comment": (400, "review_disabled"),
        "collection": (403, "collections_disabled"),
    }


def test_an_empty_download_says_so_with_a_code(admin_client):
    gallery = make_gallery(admin_client, mode="collaboration", downloads_enabled=True)
    r = TestClient(app).post(f"/api/public/g/{gallery['share_token']}/zip/check", json={})
    assert (r.status_code, r.json()["code"]) == (400, "nothing_to_download")
