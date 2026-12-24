# SPDX-FileCopyrightText: 2026 Niels Franke
# SPDX-License-Identifier: AGPL-3.0-or-later

import io
import json
import logging
import os
import uuid
from concurrent.futures import ThreadPoolExecutor

from PIL import IptcImagePlugin
from PIL import Image as PilImage
from PIL import UnidentifiedImageError
from PIL.ExifTags import IFD, TAGS

from app import maintenance
from app.config import settings
from app.storage import format_detect, psd_composite, psd_thumbnail
from app.storage.base import TEMP_SUFFIX

logger = logging.getLogger(__name__)

# Second-layer bomb guard: even if a pixel buffer is touched before our explicit dimension check,
# Pillow raises DecompressionBombError past this ceiling instead of allocating unbounded memory.
PilImage.MAX_IMAGE_PIXELS = settings.max_image_pixels

# Colour management: renditions are written in sRGB and tagged as such. Browsers assume sRGB for an
# untagged JPEG, so a wide-gamut source (Adobe RGB, ProPhoto, Display-P3) whose pixels were copied
# through verbatim looked desaturated. We now transform such sources to sRGB and embed a (tiny, ~0.6 KB)
# sRGB profile so the colours are correct. Built once; None if this Pillow build lacks LittleCMS —
# then we degrade to the previous verbatim behaviour.
try:
    from PIL import ImageCms

    _SRGB_PROFILE = ImageCms.createProfile("sRGB")
    _SRGB_ICC_BYTES = ImageCms.ImageCmsProfile(_SRGB_PROFILE).tobytes()
except Exception:  # pragma: no cover - only if Pillow is built without littlecms
    ImageCms = None
    _SRGB_PROFILE = None
    _SRGB_ICC_BYTES = None


def _profile_is_srgb(icc_bytes: bytes) -> bool:
    """True if an ICC profile's description names it sRGB (so we can skip a needless round-trip)."""
    if ImageCms is None:
        return True
    try:
        src = ImageCms.ImageCmsProfile(io.BytesIO(icc_bytes))
        return "srgb" in (ImageCms.getProfileDescription(src) or "").lower()
    except Exception:
        return False


def original_needs_srgb(path: str) -> bool:
    """Whether the file at `path` carries a non-sRGB ICC profile (→ its renditions must be colour-
    converted). Reads only the header. False on any error / untagged / already-sRGB source."""
    if ImageCms is None:
        return False
    try:
        with PilImage.open(path) as im:
            icc = im.info.get("icc_profile")
        return bool(icc) and not _profile_is_srgb(icc)
    except Exception:
        return False


def _to_srgb(img: PilImage.Image, icc_bytes: bytes | None) -> PilImage.Image:
    """Convert an image tagged with a non-sRGB ICC profile into sRGB so its colours are correct when
    the (sRGB-tagged) rendition is displayed. Untagged or already-sRGB images pass through unchanged;
    any CMS failure falls back to the original pixels. Handles RGB/RGBA/CMYK sources."""
    if not icc_bytes or ImageCms is None:
        return img
    if _profile_is_srgb(icc_bytes):
        return img
    if img.mode not in ("RGB", "RGBA", "CMYK"):
        return img
    try:
        src = ImageCms.ImageCmsProfile(io.BytesIO(icc_bytes))
        out_mode = "RGBA" if img.mode == "RGBA" else "RGB"
        return ImageCms.profileToProfile(img, src, _SRGB_PROFILE, outputMode=out_mode)
    except Exception:
        logger.warning("ICC→sRGB conversion failed; using the untagged pixels")
        return img

_EXIF_FIELDS = {
    "Make", "Model", "LensModel", "FocalLength", "FNumber",
    "ExposureTime", "ISOSpeedRatings", "DateTimeOriginal",
    "GPSLatitude", "GPSLongitude",
}

# IPTC-IIM datasets (record 2) → our response keys. Editorial/descriptive metadata
# the photographer writes in Lightroom/Photoshop/Bridge. `keywords` is repeatable.
_IPTC_FIELDS = {
    (2, 5): "title",        # Object Name
    (2, 105): "headline",
    (2, 120): "description",  # Caption/Abstract
    (2, 25): "keywords",    # repeatable
    (2, 80): "creator",     # By-line
    (2, 116): "copyright",
    (2, 110): "credit",
    (2, 90): "city",
    (2, 95): "state",       # Province/State
    (2, 101): "country",    # Country/Primary Location Name
}


def _decode_iptc(value: bytes) -> str:
    try:
        return value.decode("utf-8").strip()
    except (UnicodeDecodeError, AttributeError):
        try:
            return value.decode("latin-1").strip()
        except Exception:
            return ""


def _extract_iptc(img: PilImage.Image) -> dict | None:
    try:
        info = IptcImagePlugin.getiptcinfo(img)
        if not info:
            return None
        result: dict = {}
        for key, name in _IPTC_FIELDS.items():
            raw = info.get(key)
            if raw is None:
                continue
            if isinstance(raw, list):
                values = [s for s in (_decode_iptc(v) for v in raw) if s]
                if values:
                    result[name] = values
            else:
                s = _decode_iptc(raw)
                if s:
                    result[name] = s
        return result or None
    except Exception:
        return None


def preview_targets(high_res: bool) -> dict[str, tuple[int, int]]:
    """Rendition targets per app_settings.high_res_previews: variant dir → (long edge px, JPEG quality).

    The low-res set matches what older installs generated; the high-res set is env-configurable.
    `small` is the intermediate tier the lightbox shows on phones/tablets (so they don't pull the
    full `medium`); the browser picks it via srcset.
    """
    if high_res:
        return {"thumb": (settings.thumb_size, 82), "small": (1280, 86), "medium": (settings.medium_size, 88)}
    return {"thumb": (300, 82), "small": (1024, 86), "medium": (1920, 88)}


def _extract_exif(img: PilImage.Image) -> dict | None:
    try:
        exif = img.getexif()
        if not exif:
            return None
        # getexif() exposes only the base IFD0 tags at the top level; the photographic fields we
        # whitelist (FNumber, ISOSpeedRatings, ExposureTime, LensModel, FocalLength,
        # DateTimeOriginal) live in the Exif sub-IFD. Merge both so the lookup below sees the same
        # flat tag space the removed _getexif() did (Pillow 12 dropped _getexif).
        raw = dict(exif)
        try:
            raw.update(exif.get_ifd(IFD.Exif))
        except Exception:
            pass
        if not raw:
            return None
        result = {}
        for tag_id, value in raw.items():
            tag = TAGS.get(tag_id, tag_id)
            if tag not in _EXIF_FIELDS:
                continue
            # Convert tuples/rationals to plain Python types
            if hasattr(value, "numerator"):
                value = float(value)
            elif isinstance(value, tuple):
                value = [float(v) if hasattr(v, "numerator") else v for v in value]
            elif isinstance(value, bytes):
                continue  # skip binary blobs
            result[str(tag)] = value
        return result or None
    except Exception:
        return None


def _open_source(original_path: str, stored_filename: str) -> PilImage.Image:
    """Open an upload as a Pillow image for rendition generation.

    Pillow-native stills (jpeg/png/webp/tiff/psd) open directly. Camera RAW is decoded *only* via
    its embedded JPEG preview (``rawpy.extract_thumb``) — no sensor demosaic, so it's fast and
    bounded in memory; the camera's own rendering is also what a client expects to see. RAW files
    with no embedded preview raise (the worker marks the image errored — full demosaic is Phase 2).
    """
    if not format_detect.is_raw_filename(stored_filename):
        return PilImage.open(original_path)

    import rawpy

    with rawpy.imread(original_path) as raw:
        thumb = raw.extract_thumb()
    if thumb.format == rawpy.ThumbFormat.JPEG:
        return PilImage.open(io.BytesIO(thumb.data))
    # Some bodies embed a raw bitmap thumbnail instead of a JPEG.
    return PilImage.fromarray(thumb.data)


def _auto_rotate(img: PilImage.Image) -> PilImage.Image:
    try:
        from PIL import ImageOps
        return ImageOps.exif_transpose(img)
    except Exception:
        return img


def _to_8bit_gray(img: PilImage.Image) -> PilImage.Image:
    """Scale a greyscale image with more than 8 bits per pixel (16-bit PNG/TIFF scans, 32-bit float
    TIFF) down to 8 bits. Pillow's own ``convert`` doesn't scale, it clips: every pixel above 255 of
    65535, so practically the whole photo, turns white."""
    if img.mode == "F":
        lo, hi = 0.0, 1.0  # floating-point images hold 0..1 by convention
    else:
        img = img.convert("I")  # I;16, I;16B, … → one mode `point` can scale
        lo, hi = 0.0, 65535.0
    smallest, largest = img.getextrema()
    if largest > hi:  # a full-range 32-bit file, or floats that don't follow the convention
        lo, hi = min(0.0, float(smallest)), float(largest)
    scale = 255.0 / (hi - lo)
    # `point` with a linear function is the only one Pillow offers for these modes. L clips to 0..255.
    return img.point(lambda v: v * scale + (0.5 - lo * scale)).convert("L")


def _flatten_to_rgb(img: PilImage.Image) -> PilImage.Image:
    """Return an RGB copy, compositing any alpha onto white (JPEG has no alpha channel)."""
    if img.mode in ("I", "F") or img.mode.startswith("I;16"):
        return _to_8bit_gray(img).convert("RGB")
    copy = img.copy()
    if copy.mode in ("RGBA", "P", "LA"):
        bg = PilImage.new("RGB", copy.size, (255, 255, 255))
        if copy.mode == "P":
            copy = copy.convert("RGBA")
        bg.paste(copy, mask=copy.split()[-1] if copy.mode in ("RGBA", "LA") else None)
        copy = bg
    elif copy.mode != "RGB":
        copy = copy.convert("RGB")
    return copy


def _encode_jpeg(img: PilImage.Image, max_px: int, quality: int) -> bytes:
    """Shrink (never upscale) to a long edge of max_px and encode a progressive JPEG.

    The pixels are expected to be sRGB already (callers run `_to_srgb` first); we embed a small sRGB
    profile so the rendition is explicitly tagged and displays correctly everywhere."""
    if max(img.size) > max_px:
        img.thumbnail((max_px, max_px), PilImage.LANCZOS)
    buf = io.BytesIO()
    # progressive=True so the browser paints the whole frame coarse→sharp instead of scanning
    # top-to-bottom (baseline), which looked like the photo "loading from the top" in the lightbox.
    save_kwargs = {"quality": quality, "optimize": True, "progressive": True}
    if _SRGB_ICC_BYTES:
        save_kwargs["icc_profile"] = _SRGB_ICC_BYTES
    img.save(buf, "JPEG", **save_kwargs)
    return buf.getvalue()


def resize_bytes(data: bytes, max_px: int, quality: int) -> bytes:
    """Re-encode raw image bytes to a bounded, EXIF-stripped, sRGB progressive JPEG.

    Used to bound header/cover uploads on store and to derive the link-preview og:image, so neither
    serves a multi-MB original. EXIF is dropped (Pillow doesn't carry it without `exif=`). The
    module-level MAX_IMAGE_PIXELS ceiling guards against a decompression bomb on open."""
    with PilImage.open(io.BytesIO(data)) as img:
        # Same header-dimension guard as process_image: Pillow's MAX_IMAGE_PIXELS only *warns* at
        # the limit and raises at 2x, so without this a 480 MP PNG allocates ~1.4 GB in copy().
        w, h = img.size
        if w * h > settings.max_image_pixels:
            raise ValueError(f"Image exceeds the {settings.max_image_pixels}px area limit ({w}x{h})")
        # Colour-convert before flattening: a CMYK source must go through ICC, not a naive convert.
        rgb = _flatten_to_rgb(_to_srgb(img, img.info.get("icc_profile")))
        return _encode_jpeg(rgb, max_px, quality)


def _save_resized(
    img: PilImage.Image,
    max_px: int,
    dest_path: str,
    quality: int,
) -> None:
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    # Write-then-rename: preview_upgrade rewrites renditions that are *already being served*, and
    # nginx would otherwise hand a browser the truncated file mid-write (or a crash would leave a
    # corrupt one behind until the next sync happens to notice). The name is unique: a retry can
    # render the same photo while an earlier attempt is still at it.
    tmp_path = f"{dest_path}.{uuid.uuid4().hex}{TEMP_SUFFIX}"
    try:
        with open(tmp_path, "wb") as f:
            f.write(_encode_jpeg(_flatten_to_rgb(img), max_px, quality))
        os.replace(tmp_path, dest_path)
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


# Shared pool for rendition generation. Replaces FastAPI BackgroundTasks (which run serially in the
# request's thread after the response) so a batch upload renders several images at once. Each task
# opens its own DB session, so the pool is safe; busy_timeout (see database.py) absorbs the brief
# write contention when several finish together.
_executor = ThreadPoolExecutor(max_workers=settings.image_workers, thread_name_prefix="img-proc")


def submit_image_processing(image_id: str, gallery_id: str, stored_filename: str) -> None:
    """Enqueue thumb/small/medium generation on the worker pool (returns immediately). Counted as
    background work from enqueue so a restore waits for (or refuses on) queued renditions."""
    maintenance.submit(_executor, process_image, image_id, gallery_id, stored_filename)


# Rendering a photo is started at most this often without finishing. A restart in the middle of a
# batch is normal (every deploy); a photo that keeps taking the process down is not.
MAX_PROCESSING_ATTEMPTS = 3


def requeue_pending() -> int:
    """Pick up photos whose renditions were still outstanding when the process stopped. Runs at
    startup and after a restore; the originals are complete, only the previews are missing. Returns
    how many were queued."""
    from app.database import SessionLocal
    from app.repositories import image_repo

    db = SessionLocal()
    try:
        given_up = image_repo.fail_exhausted_pending(db, MAX_PROCESSING_ATTEMPTS)
        rows = image_repo.pending_for_processing(db)
    finally:
        db.close()
    if given_up:
        logger.warning(
            "Gave up on %d photo(s): rendering was started %d times and never finished",
            given_up, MAX_PROCESSING_ATTEMPTS,
        )
    for row in rows:
        submit_image_processing(row.id, row.gallery_id, row.stored_filename)
    if rows:
        logger.info("Resuming the renditions of %d photo(s)", len(rows))
    return len(rows)


def _discard_renditions(gallery_id: str, stored_filename: str) -> None:
    """Remove renditions that belong to no live photo any more."""
    for variant in preview_targets(True):
        try:
            os.remove(os.path.join(settings.upload_dir, gallery_id, variant, stored_filename))
        except OSError:
            pass


def process_image(image_id: str, gallery_id: str, stored_filename: str) -> None:
    """Worker task: generate thumb + small + medium renditions, then update the DB record.

    The arguments describe the photo at enqueue time. By the time this runs, or while it does, it
    may have been moved to another gallery, replaced by a new file or deleted. So the gallery comes
    from the *live* record (on-disk paths embed it), and the result is only recorded when the photo
    still is what was rendered (`image_repo.finish_processing`). Otherwise the renditions are
    removed again, and a photo that moved in the last moment is rendered once more at its new place.
    """
    from app.database import SessionLocal
    from app.repositories import gallery_repo, image_repo, settings_repo

    db = SessionLocal()

    def finish(status: str, **result) -> bool:
        """Record the outcome; False when it no longer applies (see the docstring)."""
        if image_repo.finish_processing(
            db, image_id, gallery_id=gallery_id, stored_filename=stored_filename, status=status, **result
        ):
            return True
        _discard_renditions(gallery_id, stored_filename)
        current = image_repo.get_by_id(db, image_id)
        if current is not None and current.stored_filename == stored_filename and current.gallery_id != gallery_id:
            submit_image_processing(image_id, current.gallery_id, stored_filename)
        else:
            logger.info("Dropped the renditions of %s: replaced or deleted meanwhile", image_id)
        return False

    try:
        image = image_repo.get_by_id(db, image_id)
        if image is None or image.stored_filename != stored_filename:
            return  # deleted or replaced while it was queued
        # Videos have no Pillow pipeline; nothing to render. (Upload normally skips
        # enqueuing this, but guard anyway so a stray call can't crash on a video.)
        if image.is_video:
            return
        gallery_id = image.gallery_id
        uploaded_by = image.uploaded_by
        image_repo.begin_processing(db, image_id)
        original_path = os.path.join(settings.upload_dir, gallery_id, "original", stored_filename)

        targets = preview_targets(settings_repo.get(db).high_res_previews)

        is_psb = format_detect.is_psb_filename(stored_filename)
        img = None
        if format_detect.is_psd_filename(stored_filename):
            # Pillow's PSD plugin only opens 8-bit files; a 16-bit PSD (the usual retouch export)
            # raises UnidentifiedImageError. Decode its composite ourselves, else fall through to
            # the embedded thumbnail like a PSB — a PSD must never end up as a processing error.
            try:
                img = PilImage.open(original_path)
            except UnidentifiedImageError:
                img = psd_composite.open_composite(original_path, settings.max_image_pixels)
        if img is None and (is_psb or format_detect.is_psd_filename(stored_filename)):
            # PSB preview comes from the embedded thumbnail (read from the file header — never the
            # multi-GB image data). No thumbnail (saved without "Maximize Compatibility") → store it
            # as a download-only asset with no renditions ("no_preview").
            data = psd_thumbnail.extract_thumbnail(original_path)
            if data is None:
                if not finish("no_preview", width=None, height=None, exif_data=None, iptc_data=None):
                    return
                image_repo.set_embedding_status(db, image_id, "skipped")
                from app.realtime import publish as realtime_publish
                realtime_publish(gallery_id, "image", image_id=image_id)
                logger.info("Stored PSD/PSB without preview: %s", image_id)
                return
            img = PilImage.open(io.BytesIO(data))
        elif img is None:
            img = _open_source(original_path, stored_filename)
        # Capture the source ICC profile before any transform so we can colour-manage to sRGB below.
        icc_profile = img.info.get("icc_profile")
        # Decompression-bomb / giant-dimension guard: reject on the header-declared dimensions
        # before any pixel buffer is allocated (img.copy()/thumbnail in _save_resized). A crafted
        # highly-compressible file can be tiny on disk yet huge in memory; bail early → status error.
        # Client (public) uploads get the stricter ceiling since that path is attacker-reachable —
        # unless the gallery opted into large client files (high-res originals, e.g. 60 MP).
        max_pixels = settings.max_image_pixels
        if uploaded_by:
            gallery = gallery_repo.get_by_id(db, gallery_id)
            if not (gallery and gallery.client_upload_large_files):
                max_pixels = min(max_pixels, settings.client_upload_max_pixels)
        w, h = img.size
        if w * h > max_pixels:
            raise ValueError(f"Image exceeds the {max_pixels}px area limit ({w}x{h})")
        # Read metadata from the as-opened image: exif_transpose() (in _auto_rotate) returns a
        # plain transposed copy that no longer carries the EXIF / IPTC blocks, so extracting after
        # the rotate silently dropped all EXIF and IPTC. getexif() exists on every image and is
        # empty for formats without EXIF, so _extract_exif gates the empty case itself.
        exif_dict = _extract_exif(img)
        # ensure_ascii=False stores literal UTF-8 so non-ASCII IPTC values (umlauts in keywords,
        # places, names) survive as real characters — the "All Photos" filter substring-matches the
        # extracted JSON, and SQLite's json_extract of an *array* otherwise keeps \uXXXX escapes.
        exif_json = json.dumps(exif_dict, ensure_ascii=False) if exif_dict else None
        iptc_dict = _extract_iptc(img)
        iptc_json = json.dumps(iptc_dict, ensure_ascii=False) if iptc_dict else None
        img = _auto_rotate(img)
        # Colour-manage a wide-gamut source (Adobe RGB, ProPhoto, Display-P3) to sRGB once, so every
        # rendition below is written in sRGB (and tagged as such in _encode_jpeg). Untagged / already-
        # sRGB sources pass through unchanged.
        img = _to_srgb(img, icc_profile)
        width, height = img.size

        # Look again just before writing: decode/resize above can take seconds on a large RAW, and a
        # move committed in that window would otherwise steer the renditions into the old gallery dir.
        # (move_image relocates whatever renditions already exist; anything not yet written lands
        # here in the current gallery.) What happens from here on, `finish` catches.
        db.expire_all()
        image = image_repo.get_by_id(db, image_id)
        if image is None or image.stored_filename != stored_filename:
            return
        gallery_id = image.gallery_id

        for variant, (max_px, quality) in targets.items():
            variant_path = os.path.join(settings.upload_dir, gallery_id, variant, stored_filename)
            _save_resized(img, max_px, variant_path, quality=quality)

        if not finish("done", width=width, height=height, exif_data=exif_json, iptc_data=iptc_json):
            return
        # Live-update any open gallery view now that thumb/medium exist (esp. client uploads).
        from app.realtime import publish as realtime_publish
        realtime_publish(gallery_id, "image", image_id=image_id)
        logger.info("Processed image %s (%dx%d)", image_id, width, height)

        # Queue semantic-search indexing now that renditions exist (no-op unless enabled). PSB is
        # excluded from search (the embedded thumbnail is too small to give a useful vector).
        if is_psb:
            image_repo.set_embedding_status(db, image_id, "skipped")
        else:
            from app.tasks.embed_task import submit as submit_embedding
            submit_embedding(image_id)
    except Exception:
        logger.exception("Failed to process image %s", image_id)
        # If the failure *was* a DB error the session is in a failed transaction — roll it back
        # first, or the status write raises too and the row is stranded in "pending".
        try:
            db.rollback()
            image_repo.set_processing_error(db, image_id, stored_filename)
        except Exception:
            logger.exception("Could not record processing error for image %s", image_id)
    finally:
        db.close()
