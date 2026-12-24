// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { asOwnImageWrite, createRefetchGuard, isRecentOwnImageWrite } from "./realtime-refetch-guard";
import { loadImageList, patchImageInLists } from "./image-cache";
import { createCoalescedInvalidator } from "./realtime-invalidate";
import { markSeenInTree } from "./gallery-sort";
import type { GalleryResponse, ImageResponse } from "./types";

function clock() {
  let t = 1000;
  return { now: () => t, tick: (ms = 10) => (t += ms) };
}

describe("createRefetchGuard", () => {
  it("covers a signal once a network fetch finished after it", async () => {
    const qc = new QueryClient();
    const c = clock();
    const guard = createRefetchGuard(qc, c.now);
    const snap = guard.snapshot(["galleries"]);
    c.tick();
    await qc.fetchQuery({ queryKey: ["galleries"], queryFn: async () => [1] });
    expect(guard.isCovered(["galleries"], snap)).toBe(true);
    guard.dispose();
  });

  it("does not cover when the data predates the signal", async () => {
    const qc = new QueryClient();
    const c = clock();
    const guard = createRefetchGuard(qc, c.now);
    await qc.fetchQuery({ queryKey: ["galleries"], queryFn: async () => [1] });
    c.tick();
    const snap = guard.snapshot(["galleries"]);
    expect(guard.isCovered(["galleries"], snap)).toBe(false);
    guard.dispose();
  });

  it("a setQueryData patch never covers a signal", () => {
    const qc = new QueryClient();
    const c = clock();
    const guard = createRefetchGuard(qc, c.now);
    const snap = guard.snapshot(["galleries"]);
    c.tick();
    qc.setQueryData(["galleries"], [1]);
    expect(guard.isCovered(["galleries"], snap)).toBe(false);
    guard.dispose();
  });

  it("a fetch already running when the signal arrived can't vouch for it", async () => {
    const qc = new QueryClient();
    const c = clock();
    const guard = createRefetchGuard(qc, c.now);
    let resolve!: (v: number[]) => void;
    const p = qc.fetchQuery({ queryKey: ["galleries"], queryFn: () => new Promise<number[]>((r) => (resolve = r)) });
    const snap = guard.snapshot(["galleries"]);
    c.tick();
    resolve([1]);
    await p;
    expect(guard.isCovered(["galleries"], snap)).toBe(false);
    guard.dispose();
  });

  it("nothing cached → not covered (invalidate stays a cheap no-op)", () => {
    const qc = new QueryClient();
    const guard = createRefetchGuard(qc);
    expect(guard.isCovered(["galleries"], guard.snapshot(["galleries"]))).toBe(false);
    guard.dispose();
  });
});

describe("signals on a slow line", () => {
  const KEY = ["public-images", "tok"];
  let answers: ((list: string[]) => void)[];
  let clean: () => void;
  let signal: () => void;
  let shown: () => string[] | undefined;

  beforeEach(async () => {
    vi.useFakeTimers();
    const qc = new QueryClient();
    answers = [];
    const stop = new QueryObserver<string[]>(qc, {
      queryKey: KEY,
      queryFn: () => new Promise((resolve) => answers.push(resolve)),
    }).subscribe(() => {});
    const guard = createRefetchGuard(qc);
    const inv = createCoalescedInvalidator(guard.refetch, 400, guard.snapshot);
    signal = () => inv.invalidate(KEY);
    shown = () => qc.getQueryData(KEY);
    clean = () => {
      stop();
      inv.dispose();
      guard.dispose();
      qc.clear();
    };
    answers[0](["old"]);
    await vi.advanceTimersByTimeAsync(0);
  });
  afterEach(() => {
    clean();
    vi.useRealTimers();
  });

  it("lets a running load finish, then loads once for everything that happened meanwhile", async () => {
    signal();
    await vi.advanceTimersByTimeAsync(400);
    expect(answers).toHaveLength(2); // loading …
    for (let i = 0; i < 5; i++) {
      signal(); // … while others go on
      await vi.advanceTimersByTimeAsync(700);
    }
    expect(answers).toHaveLength(2);
    answers[1](["newer"]);
    await vi.advanceTimersByTimeAsync(0);
    expect(shown()).toEqual(["newer"]);

    await vi.advanceTimersByTimeAsync(400);
    expect(answers).toHaveLength(3);
    answers[2](["newest"]);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(shown()).toEqual(["newest"]);
    expect(answers).toHaveLength(3);
  });

  it("starts over when the running load has gone silent", async () => {
    signal();
    await vi.advanceTimersByTimeAsync(400);
    signal();
    await vi.advanceTimersByTimeAsync(29_000);
    expect(answers).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(2_000);
    expect(answers).toHaveLength(3);
  });
});

describe("asOwnImageWrite", () => {
  afterEach(() => vi.useRealTimers());

  it("knows the echo of an own write, however long the answer takes", async () => {
    vi.useFakeTimers();
    let finish!: () => void;
    const write = asOwnImageWrite("a", () => new Promise<void>((resolve) => (finish = resolve)));
    vi.advanceTimersByTime(20_000);
    expect(isRecentOwnImageWrite("a")).toBe(true);
    expect(isRecentOwnImageWrite("b")).toBe(false);

    finish();
    await write;
    vi.advanceTimersByTime(2_000);
    expect(isRecentOwnImageWrite("a")).toBe(true); // the echo may be slower than the answer
    vi.advanceTimersByTime(2_000);
    expect(isRecentOwnImageWrite("a")).toBe(false);
  });

  it("stops waiting for the echo of a write that failed", async () => {
    vi.useFakeTimers();
    await expect(asOwnImageWrite("c", () => Promise.reject(new Error("no")))).rejects.toThrow("no");
    vi.advanceTimersByTime(4_000);
    expect(isRecentOwnImageWrite("c")).toBe(false);
  });
});

describe("patchImageInLists", () => {
  it("swaps the row in every matching list and keeps the list-only capture_rank", () => {
    const qc = new QueryClient();
    const a = { id: "a", color_flag: "none", capture_rank: 3 } as unknown as ImageResponse;
    const b = { id: "b", color_flag: "none", capture_rank: 1 } as unknown as ImageResponse;
    qc.setQueryData(["public-images", "tok", null], [a, b]);
    patchImageInLists(qc, ["public-images"], { ...a, color_flag: "green", capture_rank: null } as ImageResponse);
    const list = qc.getQueryData<ImageResponse[]>(["public-images", "tok", null])!;
    expect(list[0]).toMatchObject({ id: "a", color_flag: "green", capture_rank: 3 });
    expect(list[1]).toBe(b);
  });
});

describe("loadImageList", () => {
  const row = (id: string, color_flag: string, capture_rank: number | null = null) =>
    ({ id, color_flag, capture_rank }) as unknown as ImageResponse;

  it("keeps what was confirmed while the list was on its way, and nothing from before", async () => {
    const qc = new QueryClient();
    patchImageInLists(qc, ["public-images"], row("a", "blue"));
    let arrive!: (list: ImageResponse[]) => void;
    const list = loadImageList(() => new Promise((resolve) => (arrive = resolve)));
    patchImageInLists(qc, ["public-images"], row("b", "red"));
    patchImageInLists(qc, ["public-images"], row("b", "green"));
    arrive([row("a", "none", 1), row("b", "none", 2)]);
    expect(await list).toEqual([row("a", "none", 1), row("b", "green", 2)]);
    expect(await loadImageList(async () => [row("b", "none", 2)])).toEqual([row("b", "none", 2)]);
  });
});

describe("markSeenInTree", () => {
  const g = (id: string, children: GalleryResponse[] = [], last: string | null = null) =>
    ({ id, children, admin_seen_at: null, last_client_activity_at: last }) as unknown as GalleryResponse;

  it("stamps the nested gallery and leaves untouched branches by identity", () => {
    const other = g("x");
    const tree = [other, g("p", [g("c", [], "2026-01-01T00:00:00Z")])];
    const now = new Date("2026-06-01T00:00:00Z");
    const out = markSeenInTree(tree, "c", now);
    expect(out[0]).toBe(other);
    expect(out[1].children[0].admin_seen_at).toBe(now.toISOString());
  });

  it("never stamps earlier than the newest client activity (browser clock behind)", () => {
    const out = markSeenInTree([g("c", [], "2030-01-01T00:00:00.000Z")], "c", new Date("2026-01-01"));
    expect(out[0].admin_seen_at).toBe("2030-01-01T00:00:00.000Z");
  });
});
