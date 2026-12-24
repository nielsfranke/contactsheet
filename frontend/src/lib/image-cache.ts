// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import type { QueryClient } from "@tanstack/react-query";
import type { ImageResponse } from "@/lib/types";

function withRow(list: ImageResponse[], updated: ImageResponse): ImageResponse[] {
  return list.map((img) =>
    img.id === updated.id
      ? // `capture_rank` is computed across the whole list (backend `_capture_ranks`); a
        // single-row response never carries it, so keep the listed one.
        { ...updated, capture_rank: updated.capture_rank ?? img.capture_rank }
      : img,
  );
}

/** For each list on its way: the rows that were confirmed meanwhile. */
const listsUnderWay = new Set<ImageResponse[]>();

/**
 * Loads an image list; use it in the `queryFn` of every list that {@link patchImageInLists} patches.
 * The server may have read the list before a mark that has been confirmed by the time it arrives. On
 * a slow line that is common, and the list would take the mark back.
 */
export async function loadImageList(load: () => Promise<ImageResponse[]>): Promise<ImageResponse[]> {
  const confirmed: ImageResponse[] = [];
  listsUnderWay.add(confirmed);
  try {
    const list = await load();
    return confirmed.reduce(withRow, list);
  } finally {
    listsUnderWay.delete(confirmed);
  }
}

/**
 * Swap one image into every cached image list under `queryKey` (prefix match), and into those still
 * on their way — the flag/rate endpoints return the updated row, so a click doesn't have to refetch
 * the whole gallery list.
 */
export function patchImageInLists(qc: QueryClient, queryKey: readonly unknown[], updated: ImageResponse): void {
  for (const confirmed of listsUnderWay) confirmed.push(updated);
  qc.setQueriesData<ImageResponse[]>({ queryKey: queryKey as unknown[] }, (old) =>
    Array.isArray(old) ? withRow(old, updated) : old,
  );
}
