// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useEffect, useState } from "react";
import { useMutationState } from "@tanstack/react-query";
import { isAuthenticated } from "@/lib/auth";

/** First part of the mutation key of everything a viewer picks or writes: marks, comments, drawn notes. */
export const REVIEW_WRITE = "review-write";

const LATE_AFTER_MS = 4000;

/** The admin's session ran out and the page is on its way to the login: nothing left to save here. */
const isLeavingToLogin = () => window.location.pathname.startsWith("/admin") && !isAuthenticated();

/** Closing or reloading the page asks first, as long as `unsaved`. */
export function useAskBeforeClose(unsaved: boolean) {
  useEffect(() => {
    if (!unsaved) return;
    const ask = (e: BeforeUnloadEvent) => {
      if (!isLeavingToLogin()) e.preventDefault();
    };
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [unsaved]);
}

/**
 * Keeps marks and comments from getting lost with the page. While one of them has not reached the
 * server (no connection, a slow line, a server that is just restarting), closing the tab asks first.
 * Phones close a page without asking, so it also returns whether that has been taking longer than a
 * moment, for a notice (see UnsavedNotice).
 */
export function useUnsavedGuard(): boolean {
  const since = useMutationState({
    filters: { mutationKey: [REVIEW_WRITE], status: "pending" },
    select: (m) => m.state.submittedAt,
  });
  const unsaved = since.length > 0;
  const oldest = Math.min(...since); // Infinity when there is none

  useAskBeforeClose(unsaved);

  // Once it has taken long it stays so until all is saved: a notice that comes and goes helps nobody.
  const [late, setLate] = useState(false);
  useEffect(() => {
    if (oldest === Infinity) return;
    const timer = setTimeout(() => setLate(true), Math.max(0, oldest + LATE_AFTER_MS - Date.now()));
    return () => clearTimeout(timer);
  }, [oldest]);
  if (late && !unsaved) setLate(false);
  return late && unsaved;
}
