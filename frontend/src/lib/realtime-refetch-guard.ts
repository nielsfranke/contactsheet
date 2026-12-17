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
 */
export interface RefetchSnapshot {
  at: number;
  busy: boolean;
}

export interface RefetchGuard {
  snapshot(queryKey: QueryKey): RefetchSnapshot;
  isCovered(queryKey: QueryKey, snap: RefetchSnapshot): boolean;
  dispose(): void;
}

export function createRefetchGuard(qc: QueryClient, now: () => number = Date.now): RefetchGuard {
  const cache = qc.getQueryCache();
  const lastNetworkSuccess = new Map<string, number>();
  const unsubscribe = cache.subscribe((event) => {
    if (event.type === "updated" && event.action.type === "success" && !event.action.manual) {
      lastNetworkSuccess.set(event.query.queryHash, now());
    }
  });
  return {
    snapshot(queryKey) {
      return { at: now(), busy: qc.isFetching({ queryKey: queryKey as unknown[] }) > 0 };
    },
    isCovered(queryKey, snap) {
      if (snap.busy) return false;
      const queries = cache.findAll({ queryKey: queryKey as unknown[] });
      if (queries.length === 0) return false;
      return queries.every(
        (q) => q.state.fetchStatus === "fetching" || (lastNetworkSuccess.get(q.queryHash) ?? -1) >= snap.at,
      );
    },
    dispose: unsubscribe,
  };
}

/**
 * Images this browser just flagged/rated itself. Their realtime "flag" echo would otherwise
 * refetch the whole image list right after the mutation already patched the one row in place.
 */
const OWN_WRITE_WINDOW_MS = 3000;
const ownImageWrites = new Map<string, number>();

export function markOwnImageWrite(imageId: string): void {
  ownImageWrites.set(imageId, Date.now());
}

export function isRecentOwnImageWrite(imageId: string | undefined | null): boolean {
  if (!imageId) return false;
  const t = ownImageWrites.get(imageId);
  if (t === undefined) return false;
  if (Date.now() - t > OWN_WRITE_WINDOW_MS) {
    ownImageWrites.delete(imageId);
    return false;
  }
  return true;
}
