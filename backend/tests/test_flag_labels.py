# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The photographer's own names for the color flags: stored, cleaned up, handed to clients. The
stored flag values never change, so the API and the Lightroom plug-in don't notice."""

import pytest

from tests.helpers import make_gallery

URL = "/api/admin/settings"


def _public(admin_client, gallery: dict) -> dict:
    r = admin_client.get(f"/api/public/g/{gallery['share_token']}")
    assert r.status_code == 200, r.text
    return r.json()


def test_unset_by_default(admin_client):
    assert admin_client.get(URL).json()["flag_labels"] is None
    assert _public(admin_client, make_gallery(admin_client))["flag_labels"] is None


def test_names_reach_settings_and_client(admin_client):
    labels = {"green": "Selected for delivery", "blue": "Retusche gewünscht"}
    r = admin_client.patch(URL, json={"flag_labels": labels})
    assert r.status_code == 200, r.text
    assert r.json()["flag_labels"] == labels
    assert admin_client.get(URL).json()["flag_labels"] == labels
    assert _public(admin_client, make_gallery(admin_client))["flag_labels"] == labels


def test_other_settings_leave_the_names_alone(admin_client):
    admin_client.patch(URL, json={"flag_labels": {"red": "Nope"}})
    admin_client.patch(URL, json={"rating_mode": "both"})
    assert admin_client.get(URL).json()["flag_labels"] == {"red": "Nope"}


def test_blank_names_fall_back(admin_client):
    r = admin_client.patch(URL, json={"flag_labels": {"green": "  Yes \n please ", "red": "   ", "blue": None}})
    assert r.json()["flag_labels"] == {"green": "Yes please"}


@pytest.mark.parametrize("cleared", [None, {}, {"green": ""}])
def test_clearing(admin_client, cleared):
    admin_client.patch(URL, json={"flag_labels": {"green": "Yes"}})
    assert admin_client.patch(URL, json={"flag_labels": cleared}).json()["flag_labels"] is None


@pytest.mark.parametrize("bad", [{"purple": "Album"}, {"none": "Nothing"}, {"green": "x" * 41}])
def test_refused(admin_client, bad):
    assert admin_client.patch(URL, json={"flag_labels": bad}).status_code == 422


def test_the_legend_is_off_until_switched_on(admin_client):
    gallery = make_gallery(admin_client)
    assert admin_client.get(URL).json()["flag_legend_enabled"] is False
    assert _public(admin_client, gallery)["flag_legend_enabled"] is False
    assert admin_client.patch(URL, json={"flag_legend_enabled": True}).json()["flag_legend_enabled"] is True
    admin_client.patch(URL, json={"flag_labels": {"red": "Nope"}, "flag_legend_enabled": None})
    assert _public(admin_client, gallery)["flag_legend_enabled"] is True
