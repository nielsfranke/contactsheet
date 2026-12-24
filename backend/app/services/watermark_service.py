# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

import io
import logging
import hashlib
import json
import os
import shutil
import uuid

from PIL import Image as PILImage
from PIL import ImageDraw, ImageFont

from app.config import settings
from app.schemas.watermark import WatermarkSettings

logger = logging.getLogger(__name__)

# Renditions that get a watermarked copy; cached in `{gallery}/{variant}-wm/` next to the clean ones.
CACHED_VARIANTS = ("thumb", "small", "medium")


class WatermarkUnavailable(Exception):
    """An active watermark can't be applied (its file is missing or unreadable). Callers must not
    fall back to the clean image: the watermark is there to keep exactly that one private."""


_SIZE_PCT = {"small": 0.15, "medium": 0.25, "large": 0.40}          # image: width fraction
_TEXT_PCT = {"small": 0.04, "medium": 0.06, "large": 0.09}          # text: short-edge fraction


def is_active(ws: dict | None) -> bool:
    """True when the (raw JSON) watermark settings describe an active watermark."""
    if not ws:
        return False
    try:
        return WatermarkSettings.model_validate(ws).is_active()
    except Exception:
        return False


def _paste_xy(base: tuple[int, int], wm: tuple[int, int], position: str, margin: int) -> tuple[int, int]:
    """Top-left paste coordinate for a watermark of size `wm` on a `base` image, in a 3×3 grid."""
    bw, bh = base
    ww, wh = wm
    cx = (bw - ww) // 2
    cy = (bh - wh) // 2
    left, right = margin, bw - ww - margin
    top, bottom = margin, bh - wh - margin
    xs = {"left": left, "center": cx, "right": right}
    ys = {"top": top, "center": cy, "bottom": bottom}

    if position == "center":
        return cx, cy
    vert, _, horiz = position.partition("-")
    return xs.get(horiz, right), ys.get(vert, bottom)


def _apply_image_watermark(base: PILImage.Image, ws: WatermarkSettings, gallery_id: str) -> PILImage.Image:
    # `filename` is admin-controlled JSON; confine it to the gallery's own watermark dir.
    if not ws.filename or os.path.basename(ws.filename) != ws.filename or ws.filename.startswith("."):
        raise WatermarkUnavailable("invalid watermark file name")
    wm_path = os.path.join(settings.watermarks_dir, gallery_id, ws.filename)
    if not os.path.exists(wm_path):
        raise WatermarkUnavailable("watermark file is missing")

    with PILImage.open(wm_path) as wm_src:
        # Header-dimension guard before any pixel buffer exists (Pillow only raises at 2x its limit).
        if wm_src.width * wm_src.height > settings.max_image_pixels:
            raise WatermarkUnavailable("watermark file is too large")
        wm = wm_src.convert("RGBA")
        bw, _bh = base.size
        # At least 1 px each way: a wide mark on a tiny photo would round to 0 and fail to resize.
        target_w = max(1, int(bw * _SIZE_PCT.get(ws.size, 0.25)))
        ratio = target_w / wm.width
        wm_resized = wm.resize((target_w, max(1, int(wm.height * ratio))), PILImage.LANCZOS)

    r, g, b, a = wm_resized.split()
    a = a.point(lambda x: int(x * ws.opacity / 100))
    wm_resized = PILImage.merge("RGBA", (r, g, b, a))

    margin = int(base.width * 0.02)
    base.paste(wm_resized, _paste_xy(base.size, wm_resized.size, ws.position, margin), wm_resized)
    return base


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    color = color.lstrip("#")
    return int(color[0:2], 16), int(color[2:4], 16), int(color[4:6], 16)


def _apply_text_watermark(base: PILImage.Image, ws: WatermarkSettings) -> PILImage.Image:
    text = (ws.text or "").strip()
    if not text:
        return base

    bw, bh = base.size
    font_px = max(12, int(min(bw, bh) * _TEXT_PCT.get(ws.size, 0.06)))
    font = ImageFont.load_default(size=font_px)

    alpha = int(255 * ws.opacity / 100)
    r, g, b = _hex_to_rgb(ws.color)
    # Auto-contrast outline keeps text legible over light or dark photos.
    luma = 0.299 * r + 0.587 * g + 0.114 * b
    outline = (0, 0, 0) if luma > 140 else (255, 255, 255)
    stroke = max(1, font_px // 20)

    # Render the text onto its own layer so opacity applies uniformly, then composite.
    layer = PILImage.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    bbox = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    margin = int(bw * 0.02)
    x, y = _paste_xy(base.size, (tw, th), ws.position, margin)
    # textbbox can have a nonzero origin; offset so the glyphs land at (x, y).
    draw.text((x - bbox[0], y - bbox[1]), text, font=font,
              fill=(r, g, b, alpha), stroke_width=stroke, stroke_fill=(*outline, alpha))

    return PILImage.alpha_composite(base, layer)


def apply_watermark(image_bytes: bytes, gallery_id: str, wm_settings: dict) -> bytes:
    """Composite the configured watermark onto image bytes in-memory, return JPEG bytes.

    Without an active watermark the input comes back unchanged. With one, this either returns a
    marked image or raises `WatermarkUnavailable`; it never hands out the clean pixels instead."""
    if not is_active(wm_settings):
        return image_bytes
    try:
        ws = WatermarkSettings.model_validate(wm_settings)
        with PILImage.open(io.BytesIO(image_bytes)).convert("RGBA") as base:
            composed = (
                _apply_text_watermark(base, ws)
                if ws.mode == "text"
                else _apply_image_watermark(base, ws, gallery_id)
            )
            out = composed.convert("RGB")

        buf = io.BytesIO()
        out.save(buf, format="JPEG", quality=88)
        return buf.getvalue()
    except WatermarkUnavailable as exc:
        logger.error("Watermark of gallery %s can't be applied: %s", gallery_id, exc)
        raise
    except Exception as exc:
        logger.exception("Failed to apply watermark for gallery %s", gallery_id)
        raise WatermarkUnavailable(str(exc)) from exc


def save_watermark(gallery_id: str, data: bytes, original_ext: str) -> str:
    """Save uploaded watermark image, return stored filename."""
    dest_dir = os.path.join(settings.watermarks_dir, gallery_id)
    os.makedirs(dest_dir, exist_ok=True)
    filename = f"{uuid.uuid4()}{original_ext}"
    with open(os.path.join(dest_dir, filename), "wb") as f:
        f.write(data)
    return filename


def delete_watermark(gallery_id: str, filename: str) -> None:
    # `filename` comes from admin-editable settings JSON — same confinement as the render path:
    # a bare file name inside this gallery's own watermark dir, never an absolute or `..` path.
    if not filename or os.path.basename(filename) != filename or filename.startswith("."):
        return
    path = os.path.join(settings.watermarks_dir, gallery_id, filename)
    if os.path.isfile(path):
        os.unlink(path)


def composited_variant(
    gallery_id: str, image_id: str, variant: str, src_path: str, ws: dict, version: str
) -> tuple[str, str]:
    """Path + ETag of the watermarked rendition for `image_id`, compositing into the on-disk cache
    (`{variant}-wm/{image_id}_{version}_{settings-hash}.jpg`) on first use. `version` identifies the
    photo's current file (see gallery_service.media_version), so both a settings change and a
    replaced photo give a new file and a new ETag; the old one simply goes stale.

    Raises `WatermarkUnavailable` (nothing is cached) when the mark can't be applied."""
    wm_hash = hashlib.sha1(json.dumps(ws, sort_keys=True).encode()).hexdigest()[:12]
    cache_dir = os.path.join(settings.upload_dir, gallery_id, f"{variant}-wm")
    cache_path = os.path.join(cache_dir, f"{image_id}_{version}_{wm_hash}.jpg")
    etag = f'"{image_id}-{variant}-{version}-{wm_hash}"'
    if not os.path.exists(cache_path):
        with open(src_path, "rb") as f:
            img_bytes = f.read()
        composited = apply_watermark(img_bytes, gallery_id, ws)
        os.makedirs(cache_dir, exist_ok=True)
        # Atomic publish: a concurrent request must never see (and browser-cache) a half-written file.
        tmp_path = f"{cache_path}.{uuid.uuid4().hex}.tmp"
        with open(tmp_path, "wb") as f:
            f.write(composited)
        os.replace(tmp_path, cache_path)
    return cache_path, etag


def purge_cache(gallery_id: str, image_ids: list[str]) -> None:
    """Drop the cached watermarked copies of these photos in `gallery_id`. Never raises: callers are
    in the middle of moving or deleting photos, and this is only tidying up."""
    wanted = set(image_ids)
    if not wanted:
        return
    for variant in CACHED_VARIANTS:
        cache_dir = os.path.join(settings.upload_dir, gallery_id, f"{variant}-wm")
        try:
            names = os.listdir(cache_dir)
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("Could not clear the watermark cache %s: %s", cache_dir, exc)
            continue
        for name in names:
            if name.split("_", 1)[0] in wanted:
                try:
                    os.remove(os.path.join(cache_dir, name))
                except OSError:
                    pass


def purge_gallery_cache(gallery_id: str) -> None:
    """Drop all cached watermarked copies of a gallery (its watermark settings changed)."""
    for variant in CACHED_VARIANTS:
        shutil.rmtree(os.path.join(settings.upload_dir, gallery_id, f"{variant}-wm"), ignore_errors=True)
