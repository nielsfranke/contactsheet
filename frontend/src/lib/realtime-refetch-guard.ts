// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import type { QueryClient } from "@tanstack/react-query";
import type { QueryKey } from "@/lib/realtime-invalidate";

/**
 * Skips realtime refetches the client already did on its own.
 *
 * The typical case is this browser's own action: a mutation's `onSuccess` invalidates, say, the
 * gallery tree — and the server's realtime signal for the very same change arrives a moment
 * later and would refetch it a second time (470 KB at a few hundred galleries).
 *
 * A signal is "covered" for a key when, for every cached query under it:
 *  - no fetch was running when the signal arrived (a fetch started *before* might predate the
 *    change, so it can't vouch for it), and
 *  - a network fetch has finished since, or one is running now (which then started after the
 *    signal — the server publishes after committing, so that fetch sees the change).
 * Only network results count: a `setQueryData` patch (optimistic flip, single-row update) says
 * nothing about the rest of the list, so it never covers a signal.
 *
 * Otherwise `refetch` loads the key again, but never at the expense of a load that is still running:
 * started over for every signal, a list would never arrive on a slow line while others are busy. It
 * waits for that one (`"later"`) and then loads once for all signals since.
 */
export interface RefetchSnapshot {
  at: number;
  busy: boolean;
}

export interface RefetchGuard {
  snapshot(queryKey: QueryKey): RefetchSnapshot;
  isCovered(queryKey: QueryKey, snap: RefetchSnapshot): boolean;
  refetch(queryKey: QueryKey, snap: RefetchSnapshot): void | "later";
  dispose(): void;
}

/** After this long without an answer the line has probably gone silent: don't wait, start over. */
const LOAD_PATIENCE_MS = 30_000;

export function createRefetchGuard(qc: QueryClient, now: () => number = Date.now): RefetchGuard {
  const cache = qc.getQueryCache();
  const lastNetworkSuccess = new Map<string, number>();
  const unsubscribe = cache.subscribe((event) => {
    if (event.type === "updated" && event.action.type === "success" && !event.action.manual) {
      lastNetworkSuccess.set(event.query.queryHash, now());
    }
  });
  const isLoading = (queryKey: QueryKey) => qc.isFetching({ queryKey: queryKey as unknown[] }) > 0;
  const isCovered = (queryKey: QueryKey, snap: RefetchSnapshot) => {
    if (snap.busy) return false;
    const queries = cache.findAll({ queryKey: queryKey as unknown[] });
    if (queries.length === 0) return false;
    return queries.every(
      (q) => q.state.fetchStatus === "fetching" || (lastNetworkSuccess.get(q.queryHash) ?? -1) > snap.at,
    );
  };
  return {
    snapshot: (queryKey) => ({ at: now(), busy: isLoading(queryKey) }),
    isCovered,
    refetch(queryKey, snap) {
      if (isCovered(queryKey, snap)) return;
      if (isLoading(queryKey) && now() - snap.at < LOAD_PATIENCE_MS) return "later";
      qc.invalidateQueries({ queryKey: queryKey as unknown[] });
    },
    dispose: unsubscribe,
  };
}

/**
 * Images this browser is flagging/rating itself. Their realtime "flag" echo would otherwise refetch
 * the whole image list, although the mutation patches the one row in place. The echo can come any
 * time from sending the write (on a slow line long before its answer) until shortly after.
 */
const OWN_WRITE_WINDOW_MS = 3000;
const ownImageWrites = new Map<string, number>(); // image id → until when an echo is our own

export async function asOwnImageWrite<T>(imageId: string, send: () => Promise<T>): Promise<T> {
  ownImageWrites.set(imageId, Infinity);
  try {
    return await send();
  } finally {
    ownImageWrites.set(imageId, Date.now() + OWN_WRITE_WINDOW_MS);
  }
}

export function isRecentOwnImageWrite(imageId: string | undefined | null): boolean {
  const until = imageId ? ownImageWrites.get(imageId) : undefined;
  if (until === undefined) return false;
  if (Date.now() <= until) return true;
  ownImageWrites.delete(imageId!);
  return false;
}
