// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { MutationObserver, onlineManager, QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ImageResponse } from "@/lib/types";
import { imageMarkMutation, shownMarks, type MarkWrite } from "./useImageMarks";

vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));

const target = { shareToken: "tok" };
const flag = (imageId: string, color_flag: "green" | "red" | "none"): MarkWrite => ({ imageId, mark: { color_flag } });
const photo = (id: string, color_flag = "none"): ImageResponse => ({ id, color_flag, rating: 0 }) as unknown as ImageResponse;

/** What reached the server, in order: "photo id → flag". */
let arrived: string[];
let answer: (call: number) => Response | Promise<Response>;
let qc: QueryClient;

beforeEach(() => {
  arrived = [];
  answer = () => new Response("{}", { status: 200 });
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const id = /images\/([^/]+)\/flag/.exec(url)?.[1] ?? url;
    const { flag: sent } = JSON.parse(init.body as string);
    arrived.push(`${id} → ${sent}`);
    const res = await answer(arrived.length);
    return res.ok ? new Response(JSON.stringify(photo(id, sent)), { status: 200 }) : res;
  });
  qc = new QueryClient();
  qc.mount(); // resumes waiting writes when the connection is back, as in the app
});

afterEach(() => {
  onlineManager.setOnline(true);
  qc.unmount();
  qc.clear();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function marks(onRefused = vi.fn()) {
  const observer = new MutationObserver(qc, imageMarkMutation(qc, target, onRefused));
  // What React Query does on every render: hand the current render's options to the running write.
  const rerender = () => observer.setOptions(imageMarkMutation(qc, target, onRefused));
  return { set: (write: MarkWrite) => void observer.mutate(write).catch(() => {}), rerender, onRefused };
}

describe("imageMarkMutation", () => {
  it("writes a mark made offline to the photo it was made on, not to the one shown later", async () => {
    qc.setQueryData(["public-images", "tok"], [photo("first"), photo("second")]);
    const { set, rerender } = marks();
    onlineManager.setOnline(false);
    set(flag("first", "green"));
    rerender(); // the viewer pages on to the second photo
    await vi.waitFor(() => expect(qc.getMutationCache().getAll()[0].state.isPaused).toBe(true));
    expect(arrived).toEqual([]);

    onlineManager.setOnline(true);
    await vi.waitFor(() => expect(arrived).toEqual(["first → green"]));
    await vi.waitFor(() =>
      expect(qc.getQueryData<ImageResponse[]>(["public-images", "tok"])?.map((i) => i.color_flag)).toEqual(["green", "none"]),
    );
  });

  it("sends marks one after another, in the order they were made", async () => {
    let running = 0;
    let atOnce = 0;
    answer = async () => {
      atOnce = Math.max(atOnce, ++running);
      await new Promise((r) => setTimeout(r, 5));
      running--;
      return new Response("{}", { status: 200 });
    };
    const { set } = marks();
    onlineManager.setOnline(false);
    set(flag("first", "green"));
    set(flag("second", "red"));
    set(flag("first", "red"));
    onlineManager.setOnline(true);
    await vi.waitFor(() => expect(arrived).toEqual(["first → green", "second → red", "first → red"]));
    expect(atOnce).toBe(1);
  });

  it("tries again when the server hiccups", async () => {
    vi.useFakeTimers();
    answer = (call) => new Response("", { status: call === 1 ? 502 : 200 });
    const { set, onRefused } = marks();
    set(flag("first", "green"));
    await vi.advanceTimersByTimeAsync(5_000);
    expect(arrived).toEqual(["first → green", "first → green"]);
    expect(onRefused).not.toHaveBeenCalled();
  });

  it("reports a refusal at once and doesn't insist", async () => {
    answer = () => new Response(JSON.stringify({ detail: "no" }), { status: 403 });
    const { set, onRefused } = marks();
    set(flag("first", "green"));
    await vi.waitFor(() => expect(onRefused).toHaveBeenCalledTimes(1));
    expect(arrived).toEqual(["first → green"]);
  });
});

describe("shownMarks", () => {
  it("shows what is stored when nothing is on its way", () => {
    expect(shownMarks({ id: "a", color_flag: "green", rating: 3 }, [])).toEqual({ flag: "green", rating: 3 });
    expect(shownMarks(undefined, [flag("a", "red")])).toEqual({ flag: "none", rating: 0 });
  });

  it("shows the newest pick for this photo and leaves the other mark alone", () => {
    const pending: MarkWrite[] = [
      flag("a", "red"),
      flag("b", "green"),
      { imageId: "a", mark: { rating: 5 } },
      flag("a", "none"),
    ];
    expect(shownMarks({ id: "a", color_flag: "green", rating: 3 }, pending)).toEqual({ flag: "none", rating: 5 });
    expect(shownMarks({ id: "b", color_flag: "none", rating: 2 }, pending)).toEqual({ flag: "green", rating: 2 });
  });
});
