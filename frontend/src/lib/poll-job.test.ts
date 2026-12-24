// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { pollJob } from "./poll-job";

const failure = (status?: number) => Object.assign(new Error("x"), { status });

describe("pollJob", () => {
  beforeEach(() => void vi.useFakeTimers());
  afterEach(() => void vi.useRealTimers());

  it("waits as long as the job needs", async () => {
    const start = Date.now();
    const HOURS_3 = 3 * 3_600_000;
    const ask = vi.fn(async () => ({ status: Date.now() - start < HOURS_3 ? "running" : "ready" }));
    const done = pollJob(ask, { current: true });
    await vi.advanceTimersByTimeAsync(HOURS_3 + 10_000);
    await expect(done).resolves.toEqual({ status: "ready" });
    expect(ask.mock.calls.length).toBeLessThan(2_500);
  });

  it("rides out a restart and a lost connection", async () => {
    const ask = vi
      .fn<() => Promise<{ status: string }>>()
      .mockRejectedValueOnce(failure(502))
      .mockRejectedValueOnce(failure())
      .mockResolvedValue({ status: "error" });
    const done = pollJob(ask, { current: true });
    await vi.advanceTimersByTimeAsync(10_000);
    await expect(done).resolves.toEqual({ status: "error" });
  });

  it("gives up when the server doesn't know the job", async () => {
    await expect(pollJob(async () => { throw failure(404); }, { current: true })).rejects.toThrow();
  });

  it("stops when the page is left", async () => {
    const alive = { current: true };
    const ask = vi.fn(async () => ({ status: "running" }));
    const done = pollJob(ask, alive);
    await vi.advanceTimersByTimeAsync(2_000);
    alive.current = false;
    await vi.advanceTimersByTimeAsync(60_000);
    await expect(done).resolves.toBeNull();
    expect(ask).toHaveBeenCalledTimes(2);
  });
});
