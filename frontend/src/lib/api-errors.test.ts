// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { afterEach, describe, expect, it, vi } from "vitest";
import { api, getErrorCode, isTemporaryError } from "./api";

const failed = (status: number, body?: object) => Object.assign(new Error("x"), { status, body });

describe("getErrorCode", () => {
  it("prefers the code the server sent", () => {
    expect(getErrorCode(failed(503, { code: "watermark_unavailable" }))).toBe("watermark_unavailable");
    expect(getErrorCode(Object.assign(new Error("x"), { status: 413, code: "upload_too_large" }))).toBe("upload_too_large");
  });

  it("names the failures that arrive without one", () => {
    expect(getErrorCode(failed(429))).toBe("rate_limited");
    expect(getErrorCode(failed(502))).toBe("server_error");
    expect(getErrorCode(failed(404, { detail: "Image not found" }))).toBe("not_found");
    expect(getErrorCode(failed(409))).toBeUndefined();
  });
});

describe("isTemporaryError", () => {
  it("is true when asking again can help", () => {
    for (const err of [new TypeError("Failed to fetch"), failed(500), failed(502), failed(503), failed(429)]) {
      expect(isTemporaryError(err)).toBe(true);
    }
  });

  it("is false for a decision", () => {
    for (const status of [400, 401, 403, 404, 410, 413]) expect(isTemporaryError(failed(status))).toBe(false);
  });
});

describe("a request without an answer", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("fails with a code instead of the browser's own wording", async () => {
    vi.stubGlobal("fetch", async () => { throw new TypeError("Load failed"); });
    const err = await api.public.getGallery("tok").catch((e) => e);
    expect(getErrorCode(err)).toBe("network_error");
    expect(isTemporaryError(err)).toBe(true);
  });
});

describe("zip download", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sends a large selection in the body and keeps the link short", async () => {
    const fetched = vi.fn(async () => new Response(JSON.stringify({ selection: "key" }), { status: 200 }));
    vi.stubGlobal("fetch", fetched);
    const images = Array.from({ length: 2000 }, (_, i) => `image-${i}`);
    const { selection } = await api.public.zipPrepare("tok", { images }, "jwt");
    const [url, init] = fetched.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toMatch(/\/api\/public\/g\/tok\/zip\/check$/);
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({ images });
    expect(api.public.zipStreamUrl("tok", selection, "jwt")).toBe("/api/public/g/tok/zip/stream?selection=key&token=jwt");
  });
});
