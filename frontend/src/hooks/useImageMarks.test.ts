// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { onlineManager, QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { loadImageList } from "@/lib/image-cache";
import type { ImageResponse } from "@/lib/types";
import { sendMark, shownMarks, type MarkWrite } from "./useImageMarks";

vi.mock("sonner", () => ({ toast: { error: vi.fn() } }));

const target = { shareToken: "tok" };
const LIST = ["public-images", "tok"];
const flag = (imageId: string, color_flag: "green" | "red" | "none"): MarkWrite => ({ imageId, mark: { color_flag } });
const photo = (id: string, color_flag = "none"): ImageResponse => ({ id, color_flag, rating: 0 }) as unknown as ImageResponse;

/** What reached the server, in order: "photo id → flag". */
let arrived: string[];
let answer: (call: number, id: string) => Response | Promise<Response>;
let onRefused: ReturnType<typeof vi.fn<(err: unknown) => void>>;
let qc: QueryClient;

const ok = () => new Response("{}", { status: 200 });
const set = (write: MarkWrite) => sendMark(qc, target, write, onRefused);
const flagsInList = () => qc.getQueryData<ImageResponse[]>(LIST)?.map((i) => i.color_flag);
const underWay = () => qc.isMutating();

beforeEach(() => {
  arrived = [];
  answer = ok;
  onRefused = vi.fn<(err: unknown) => void>();
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const id = /images\/([^/]+)\/flag/.exec(url)?.[1] ?? url;
    const { flag: sent } = JSON.parse(init.body as string);
    arrived.push(`${id} → ${sent}`);
    const res = await answer(arrived.length, id);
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

describe("sendMark", () => {
  it("sends marks made offline once the connection is back, each to its own photo", async () => {
    qc.setQueryData(LIST, [photo("first"), photo("second")]);
    onlineManager.setOnline(false);
    set(flag("first", "green"));
    await vi.waitFor(() => expect(qc.getMutationCache().getAll()[0].state.isPaused).toBe(true));
    expect(arrived).toEqual([]);

    onlineManager.setOnline(true);
    await vi.waitFor(() => expect(flagsInList()).toEqual(["green", "none"]));
    expect(arrived).toEqual(["first → green"]);
  });

  it("keeps the order on one photo", async () => {
    let running = 0;
    let atOnce = 0;
    answer = async () => {
      atOnce = Math.max(atOnce, ++running);
      await new Promise((r) => setTimeout(r, 5));
      running--;
      return ok();
    };
    onlineManager.setOnline(false);
    set(flag("first", "green"));
    set(flag("first", "red"));
    set(flag("first", "none"));
    onlineManager.setOnline(true);
    await vi.waitFor(() => expect(arrived).toEqual(["first → green", "first → red", "first → none"]));
    expect(atOnce).toBe(1);
  });

  it("holds up no other photo when an answer is slow or never comes", async () => {
    answer = (_call, id) => (id === "stuck" ? new Promise<Response>(() => {}) : ok());
    qc.setQueryData(LIST, [photo("stuck"), photo("b"), photo("c")]);
    set(flag("stuck", "green"));
    set(flag("b", "green"));
    set(flag("c", "red"));
    await vi.waitFor(() => expect(flagsInList()).toEqual(["none", "green", "red"]));
    expect(underWay()).toBe(1);
  });

  it("tries again when the server hiccups", async () => {
    vi.useFakeTimers();
    answer = (call) => new Response("", { status: call === 1 ? 502 : 200 });
    set(flag("first", "green"));
    await vi.advanceTimersByTimeAsync(5_000);
    expect(arrived).toEqual(["first → green", "first → green"]);
    expect(onRefused).not.toHaveBeenCalled();
  });

  it("waits out the rate limit instead of dropping the mark", async () => {
    vi.useFakeTimers();
    answer = (call) => new Response("", { status: call <= 6 ? 429 : 200 });
    set(flag("first", "green"));
    await vi.advanceTimersByTimeAsync(130_000);
    expect(arrived).toHaveLength(7);
    expect(underWay()).toBe(0);
    expect(onRefused).not.toHaveBeenCalled();
  });

  it("reports a refusal at once and doesn't insist", async () => {
    answer = () => new Response(JSON.stringify({ detail: "no" }), { status: 403 });
    set(flag("first", "green"));
    await vi.waitFor(() => expect(onRefused).toHaveBeenCalledTimes(1));
    expect(arrived).toEqual(["first → green"]);
  });

  it("doesn't let a list that was read before the mark take it back", async () => {
    const lists: ((photos: ImageResponse[]) => void)[] = [];
    const list = new QueryObserver<ImageResponse[]>(qc, {
      queryKey: LIST,
      queryFn: () => loadImageList(() => new Promise((resolve) => lists.push(resolve))),
      initialData: [photo("first"), photo("second")],
    });
    const seen: string[] = [];
    // Subscribing starts the load: the server reads the list now …
    const stop = list.subscribe(({ data }) => seen.push(data!.map((i) => i.color_flag).join()));
    await vi.waitFor(() => expect(lists).toHaveLength(1));
    set(flag("first", "green")); // … and stores the mark after that
    await vi.waitFor(() => expect(flagsInList()).toEqual(["green", "none"]));
    lists[0]([photo("first"), photo("second", "red")]);
    await vi.waitFor(() => expect(qc.isFetching()).toBe(0));
    expect(flagsInList()).toEqual(["green", "red"]);
    // Neither loaded once more nor gone for a moment.
    expect(lists).toHaveLength(1);
    expect(seen.slice(seen.indexOf("green,none"))).not.toContain("none,red");
    stop();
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
