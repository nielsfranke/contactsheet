// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

import { isTemporaryError } from "./api";

/** Ask often at first, for the small jobs, then less so. */
const pause = (attempt: number) => (attempt < 40 ? 1_500 : 5_000);

/**
 * Ask for a job (backup, ZIP) until it is through, however long that takes: a big library is hours of
 * work. It can't go on for ever, because the server ends every job one way or the other, also those
 * a restart cut short. A request that fails in between says nothing about the job, so just ask again.
 * Resolves to null when `alive` drops (the page was left).
 */
export async function pollJob<J extends { status: string }>(
  ask: () => Promise<J>,
  alive: { current: boolean },
): Promise<J | null> {
  for (let attempt = 0; alive.current; attempt++) {
    try {
      const job = await ask();
      if (job.status === "ready" || job.status === "error") return alive.current ? job : null;
    } catch (err) {
      if (!isTemporaryError(err)) throw err;
    }
    await new Promise((r) => setTimeout(r, pause(attempt)));
  }
  return null;
}
