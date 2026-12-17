// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import type { QueryClient } from "@tanstack/react-query";
import type { ImageResponse } from "@/lib/types";

/**
 * Swap one image into every cached image list under `queryKey` (prefix match) — the flag/rate
 * endpoints return the updated row, so a click doesn't have to refetch the whole gallery list.
 */
export function patchImageInLists(qc: QueryClient, queryKey: readonly unknown[], updated: ImageResponse): void {
  qc.setQueriesData<ImageResponse[]>({ queryKey: queryKey as unknown[] }, (old) =>
    Array.isArray(old)
      ? old.map((img) =>
          img.id === updated.id
            ? // `capture_rank` is computed across the whole list (backend `_capture_ranks`); a
              // single-row response never carries it, so keep the listed one.
              { ...updated, capture_rank: updated.capture_rank ?? img.capture_rank }
            : img,
        )
      : old,
  );
}
