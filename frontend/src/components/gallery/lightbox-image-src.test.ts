// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { describe, expect, it } from "vitest";
import type { ImageResponse } from "@/lib/types";
import { photoSrc, variantSrc } from "./lightbox-image-src";

function img(over: Partial<ImageResponse> = {}): ImageResponse {
  return {
    id: "abc",
    small_url: "/s.jpg",
    medium_url: "/m.jpg",
    thumb_url: "/t.jpg",
    ...over,
  } as ImageResponse;
}

describe("variantSrc", () => {
  it("serves the rendition the server named", () => {
    expect(variantSrc(img(), "small")).toBe("/s.jpg");
    expect(variantSrc(img(), "medium")).toBe("/m.jpg");
  });

  it("keeps the version in a protected photo's URL and adds the gallery token", () => {
    // Without `?v=` a replaced photo would keep its address, and the browser its old picture.
    const im = img({
      small_url: "/api/public/g/tok/images/abc/small?v=12-34",
      medium_url: "/api/public/g/tok/images/abc/medium?v=12-34",
    });
    expect(variantSrc(im, "medium")).toBe("/api/public/g/tok/images/abc/medium?v=12-34");
    expect(variantSrc(im, "medium", "a.b+c")).toBe("/api/public/g/tok/images/abc/medium?v=12-34&token=a.b%2Bc");
    expect(variantSrc(im, "small", "jwt")).toBe("/api/public/g/tok/images/abc/small?v=12-34&token=jwt");
  });

  it("doesn't put the gallery token into a static URL", () => {
    expect(variantSrc(img(), "medium", "jwt")).toBe("/m.jpg");
  });

  it("falls back small → medium → thumb when larger tiers are missing", () => {
    expect(variantSrc(img({ small_url: null }), "small")).toBe("/m.jpg");
    expect(variantSrc(img({ small_url: null, medium_url: null }), "small")).toBe("/t.jpg");
    expect(variantSrc(img({ medium_url: null }), "medium")).toBe("/t.jpg");
  });

  it("returns an empty string when no rendition exists yet (still processing)", () => {
    const blank = img({ small_url: null, medium_url: null, thumb_url: null });
    expect(variantSrc(blank, "small")).toBe("");
    expect(variantSrc(blank, "medium", "jwt")).toBe("");
  });
});

describe("photoSrc", () => {
  it("picks small on compact viewports and medium otherwise", () => {
    expect(photoSrc(img(), true)).toBe("/s.jpg");
    expect(photoSrc(img(), false)).toBe("/m.jpg");
  });
});
