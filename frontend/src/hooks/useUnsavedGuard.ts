// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useEffect } from "react";
import { useMutationState } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { toast } from "sonner";
import { isAuthenticated } from "@/lib/auth";

/** First part of the mutation key of everything a viewer picks or writes: marks, comments, drawn notes. */
export const REVIEW_WRITE = "review-write";

const NOTICE = "still-saving";
const NOTICE_AFTER_MS = 4000;

/** The admin's session ran out and the page is on its way to the login: nothing left to save here. */
const isLeavingToLogin = () => window.location.pathname.startsWith("/admin") && !isAuthenticated();

/**
 * Keeps marks and comments from getting lost with the page. While one of them has not reached the
 * server (no connection, a slow line, a server that is just restarting), closing the tab asks first,
 * and one that takes longer than a moment is announced: phones close a page without asking.
 */
export function useUnsavedGuard() {
  const t = useTranslations("common");
  const since = useMutationState({
    filters: { mutationKey: [REVIEW_WRITE], status: "pending" },
    select: (m) => m.state.submittedAt,
  });
  const unsaved = since.length > 0;
  const oldest = Math.min(...since); // Infinity when there is none

  useEffect(() => {
    if (!unsaved) return;
    const ask = (e: BeforeUnloadEvent) => {
      if (!isLeavingToLogin()) e.preventDefault();
    };
    window.addEventListener("beforeunload", ask);
    return () => {
      window.removeEventListener("beforeunload", ask);
      toast.dismiss(NOTICE);
    };
  }, [unsaved]);

  useEffect(() => {
    if (oldest === Infinity) return;
    const timer = setTimeout(
      () => toast.loading(t("stillSaving"), { id: NOTICE }),
      Math.max(0, oldest + NOTICE_AFTER_MS - Date.now()),
    );
    return () => clearTimeout(timer);
  }, [oldest, t]);
}
