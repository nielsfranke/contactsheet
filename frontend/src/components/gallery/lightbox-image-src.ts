// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import type { ImageResponse } from "@/lib/types";
import { withGalleryToken } from "@/lib/gridLayout";

/** Just the rendition URLs the source resolver reads — keeps the helpers pure and testable. */
type Renditions = Pick<ImageResponse, "small_url" | "medium_url" | "thumb_url">;

/**
 * The URL for one rendition of a lightbox slide, falling back down the chain (small → medium →
 * thumb) so a slide is never blank while a larger tier is still rendering.
 *
 * Always the URL the server sent, never one built here: the serializer already points protected
 * galleries (watermark, downloads off, password, expiry) at the access-checked proxy, and its URL
 * names the version of the file. Without that a replaced photo keeps its address, and the browser
 * its old picture.
 *
 * `galleryToken` is the JWT of a password-protected gallery. Proxy URLs land in <img src>, which
 * can't carry an Authorization header, so it rides in `?token=` (same contract as the zip stream).
 */
export function variantSrc(im: Renditions, variant: "small" | "medium", galleryToken?: string): string {
  const url =
    variant === "small"
      ? im.small_url ?? im.medium_url ?? im.thumb_url ?? ""
      : im.medium_url ?? im.thumb_url ?? "";
  return withGalleryToken(url, galleryToken);
}

/** The displayed source for a slide: `small` on phone-class viewports, `medium` elsewhere. */
export function photoSrc(im: Renditions, compact: boolean, galleryToken?: string): string {
  return variantSrc(im, compact ? "small" : "medium", galleryToken);
}
