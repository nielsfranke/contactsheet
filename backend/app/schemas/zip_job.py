# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

FilterType = Literal["all", "flagged", "green", "red", "yellow", "blue"]


class ZipJobCreate(BaseModel):
    filter_type: FilterType = "all"
    # Optional: include these direct sub-galleries (each in its own folder).
    subgallery_ids: list[str] = []
    # Optional: download only this selection of images (flat archive). Takes precedence.
    image_ids: list[str] = Field(default_factory=list, max_length=10_000)


class PublicZipRequest(BaseModel):
    """What a visitor wants in their ZIP: exactly these `images` (a filtered or hand-picked
    selection) or, without them, the whole gallery plus the sub-galleries in `subs` (share tokens)."""

    images: list[str] | None = Field(default=None, max_length=50_000)
    subs: list[str] = Field(default_factory=list, max_length=1_000)


class PublicZipSelection(BaseModel):
    """Key of the remembered selection, to be passed on as `/zip/stream?selection=…`."""

    selection: str


class ZipJobResponse(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    gallery_id: str
    status: str
    filter_type: str
    image_count: int | None
    error_message: str | None
    created_at: datetime
    ready_at: datetime | None
    download_url: str | None = None
