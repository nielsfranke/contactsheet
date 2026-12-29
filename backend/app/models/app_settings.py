# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

from sqlalchemy import JSON, Boolean, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AppSettings(Base):
    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    instance_name: Mapped[str] = mapped_column(String(255), nullable=False, default="ContactSheet")
    accent_color: Mapped[str] = mapped_column(String(20), nullable=False, default="#000000")
    # Render accent-filled primary CTAs as a subtle gradient (derived from accent_color in CSS).
    accent_gradient: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    logo_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    admin_theme: Mapped[str] = mapped_column(String(10), nullable=False, default="light")
    # Admin UI language (BCP-47 short code). Source of truth for the photographer's locale; the
    # frontend mirrors it to the NEXT_LOCALE cookie for SSR. Public clients are auto-detected.
    admin_locale: Mapped[str] = mapped_column(String(10), nullable=False, default="en")

    # Admin masthead branding (the top-left box). brand_display: "logo_name" / "logo_only" /
    # "name_only". brand_font is a gallery-font registry key; brand_color a hex (None = theme fg).
    brand_display: Mapped[str] = mapped_column(String(20), nullable=False, default="logo_name")
    brand_font: Mapped[str] = mapped_column(String(40), nullable=False, default="sans")
    brand_color: Mapped[str | None] = mapped_column(String(20), nullable=True)
    tagline: Mapped[str | None] = mapped_column(String(120), nullable=True)

    # Public origin for client share links (e.g. behind a reverse proxy). None = use request host.
    public_base_url: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Source-code repository URL offered to users (AGPL §13). None = upstream default (frontend).
    source_url: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Legal pages shown in the public gallery's always-on legal strip. Plain text (rendered with
    # preserved line breaks, never as HTML). Empty/None = the page 404s and its footer link is
    # hidden. See docs/architecture/impressum-and-powered-by-strip.md.
    impressum: Mapped[str | None] = mapped_column(Text, nullable=True)
    privacy: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Upstream "Support ♥" link in the legal strip. The model default (True) and the migration's
    # server_default ("0") deliberately DISAGREE — that asymmetry *is* the feature:
    #   • fresh install  → migrations build an empty table, then settings_repo.get() INSERTs the
    #     singleton using this Python-side default   → True  (support link on)
    #   • existing install → add_column backfills the existing row from the server default
    #                                                → False (support link stays off)
    # The AGPL §13 "Source" link beside it is NOT gated by this — §13 is not an opt-out.
    support_link_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # Public lightbox backdrop tone: "dimmed" (black/95, default), "black", "white", "transparent".
    lightbox_backdrop: Mapped[str] = mapped_column(String(20), nullable=False, default="dimmed")

    # Desktop review-lightbox zoom control (slider/wheel): on/off + how far it may zoom.
    # Max is relative to fit: "200" | "300" | "400" (percent), or "original" = the photo's 1:1
    # original pixel size (varies per photo). Mobile pinch-zoom is unaffected.
    lightbox_zoom_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    lightbox_zoom_max: Mapped[str] = mapped_column(String(10), nullable=False, default="400")

    # High-resolution renditions (800px thumbs / 2560px mediums) vs. the lighter
    # 300px / 1920px set; toggling regenerates existing files in the background.
    high_res_previews: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    # Auto-fill a gallery's opener/header from its own photos when none is set manually. Opt-in,
    # off by default. Pure display-time fallback (no baked file) computed in the public serializer;
    # a manual header always wins. See docs/proposals/auto-header-image.md.
    auto_header_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Instance-wide rating style: "flags" (color flags) | "stars" (1–5). Switches the whole
    # instance between the two; never both. Stars and flags are stored in separate columns so
    # switching is non-destructive.
    rating_mode: Mapped[str] = mapped_column(String(10), nullable=False, default="flags")
    # The photographer's own names for the color flags, {"green": "…", …} (shape:
    # schemas.settings.FlagLabels). A missing color keeps its translated built-in name; None = all
    # do. Display only: the stored flag values never change.
    flag_labels: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # A legend of the flag names above the photos of a review gallery.
    flag_legend_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # Default look & behaviour for newly created galleries, one preset per mode.
    # None = built-in model defaults; shape is validated by schemas.settings.GalleryPreset.
    preset_presentation: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    preset_collaboration: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Admin-only view preferences (never affect the public gallery).
    # "mirror" = admin photo grid follows each gallery's client look (WYSIWYG); "custom" = use
    # admin_grid_view. admin_grid_view is a look blob (shape: schemas.settings.AdminGridView);
    # None = built-in defaults.
    admin_grid_mode: Mapped[str] = mapped_column(String(10), nullable=False, default="mirror")
    admin_grid_view: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Gallery-overview grid (/admin/galleries) look & order.
    overview_size: Mapped[str] = mapped_column(String(10), nullable=False, default="medium")
    overview_shape: Mapped[str] = mapped_column(String(10), nullable=False, default="square")
    overview_spacing: Mapped[str] = mapped_column(String(10), nullable=False, default="medium")
    overview_corners: Mapped[str] = mapped_column(String(10), nullable=False, default="round")
    overview_sort: Mapped[str] = mapped_column(String(20), nullable=False, default="created")
    # Direction of overview_sort / left-tree order: "asc" or "desc". Default newest-first.
    overview_sort_dir: Mapped[str] = mapped_column(String(4), nullable=False, default="desc")
    # How galleries render below the md breakpoint (phones): the cover "grid" or a compact "list"
    # of rows. Applies to the overview + a gallery's sub-galleries; md+ uses overview_layout.
    overview_mobile_layout: Mapped[str] = mapped_column(String(10), nullable=False, default="grid")
    # How the overview renders at md and up: the cover "grid" (sized by overview_size), a dense
    # "compact" grid, or "list" rows. Switched from the overview toolbar.
    overview_layout: Mapped[str] = mapped_column(String(10), nullable=False, default="grid")
    # A folder with no cover of its own shows a mosaic of its sub-galleries' covers instead of the
    # name placeholder. Display-only (computed client-side from the tree).
    overview_mosaic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Instance-wide default photo sort for galleries (sticky: the admin in-gallery view writes
    # this back on change; the client gallery seeds its initial sort from it). Keys mirror the
    # toolbar: manual / filename / date / captured.
    gallery_sort: Mapped[str] = mapped_column(String(12), nullable=False, default="captured")
    gallery_sort_dir: Mapped[str] = mapped_column(String(4), nullable=False, default="asc")

    # Public gallery branding footer (business name, website, contact/social links).
    # footer holds the content blob (shape: schemas.settings.FooterSettings); None = unset.
    footer_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    footer: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Notifications config blob (shape: schemas.notifications.NotificationSettings); None = unset.
    # Holds the global master switch, per-event-type toggles, and the Apprise channel list.
    notifications: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Semantic content-search config blob (shape: schemas.settings.SemanticSearchSettings);
    # None = unset/off. Holds the master switch, encoder model name, and default threshold.
    # Off by default — indexing and the ML sidecar only run once an admin opts in.
    semantic_search: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    # Activity-log IP capture (privacy-sensitive — off by default). When on, public events
    # (view/download/upload) store the client IP; gallery opens are also logged (deduped per IP).
    # IPs are scrubbed to NULL after `activity_ip_retention_days`.
    activity_ip_logging: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    activity_ip_retention_days: Mapped[int] = mapped_column(Integer, nullable=False, default=90)

    # Setup wizard
    setup_complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    admin_username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    admin_password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    secret_key: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Admin session generation. Embedded as the "ver" claim in admin JWTs; bumping it (via
    # "sign out everywhere") invalidates every previously issued admin token at once. Held in
    # runtime_config after startup so the auth dependency needs no per-request DB read.
    token_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
