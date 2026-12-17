// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

/**
 * Coalesces React Query invalidations triggered by realtime signals.
 *
 * A bulk upload emits one WS signal per image (~100 in a few seconds); invalidating — and thus
 * refetching — per signal hammers the backend and its DB pool (see
 * docs/architecture/db-connection-pool-under-bulk-upload.md). Collect the distinct query keys
 * touched within a short window and flush them once, capping refetches to a few per second
 * instead of one per event. 400 ms is imperceptible for other-users'-activity updates.
 *
 * Pure (no React / query-client import) so both realtime hooks share it and it unit-tests in
 * the node vitest environment.
 */

export type QueryKey = readonly unknown[];

export interface CoalescedInvalidator {
  /** Queue a key; it flushes with everything else queued in the same window. */
  invalidate(queryKey: QueryKey): void;
  /** Drop the pending window (unmount). Queued keys are discarded, not flushed. */
  dispose(): void;
}

export const REALTIME_FLUSH_MS = 400;

/**
 * Slower window for the expensive admin queries (the whole gallery tree, the detail endpoint)
 * that a bulk upload pokes with one "image" signal per processed photo: their counts can lag a
 * few seconds, while the image grid itself keeps the snappy default.
 */
export const REALTIME_SLOW_FLUSH_MS = 3000;

/**
 * `snapshot` (optional) is taken when a key is *first* queued in a window and handed to `flush`
 * — it lets the flush ask "has this query already been refetched since the signal arrived?"
 * (see lib/realtime-refetch-guard.ts).
 */
export function createCoalescedInvalidator<S = undefined>(
  flush: (queryKey: QueryKey, snapshot: S) => void,
  flushMs: number = REALTIME_FLUSH_MS,
  snapshot?: (queryKey: QueryKey) => S,
): CoalescedInvalidator {
  const pending = new Map<string, { qk: QueryKey; snap: S }>();
  let timer: ReturnType<typeof setTimeout> | undefined;
  return {
    invalidate(queryKey) {
      const id = JSON.stringify(queryKey);
      if (!pending.has(id)) pending.set(id, { qk: queryKey, snap: snapshot?.(queryKey) as S });
      if (timer) return;
      timer = setTimeout(() => {
        timer = undefined;
        const entries = [...pending.values()];
        pending.clear();
        for (const { qk, snap } of entries) flush(qk, snap);
      }, flushMs);
    },
    dispose() {
      if (timer) clearTimeout(timer);
      timer = undefined;
      pending.clear();
    },
  };
}
