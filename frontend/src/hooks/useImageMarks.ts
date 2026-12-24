// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useCallback } from "react";
import { MutationObserver, useMutationState, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { api, isTemporaryError } from "@/lib/api";
import { patchImageInLists } from "@/lib/image-cache";
import { asOwnImageWrite } from "@/lib/realtime-refetch-guard";
import type { ColorFlag, ImageResponse, Rating } from "@/lib/types";
import { useErrorText } from "./useErrorText";
import { REVIEW_WRITE } from "./useUnsavedGuard";

/** Where a shared mark is written: the admin endpoint, or the public one behind the share link. */
export interface MarkTarget {
  adminGalleryId?: string;
  shareToken?: string;
  galleryToken?: string;
}

/** The flag or the stars of a photo — each write carries exactly one of the two. */
export type Mark = { color_flag: ColorFlag } | { rating: Rating };

/** One write. The photo travels with it: a write that waits for the connection runs later, when the
 *  lightbox may long show another photo, so it must never look up "the current image" by itself. */
export interface MarkWrite {
  imageId: string;
  mark: Mark;
}

const MARK_KEY = [REVIEW_WRITE, "mark"];
const RETRIES = 3;
/** A rate limit, the app's or that of a proxy in front of it, only asks for patience: 5 minutes. */
const RATE_LIMIT_RETRIES = 15;
const RATE_LIMIT_WAIT_MS = 20_000;

const isRateLimited = (err: unknown) => (err as { status?: number }).status === 429;

function writeMark({ adminGalleryId, shareToken, galleryToken }: MarkTarget, { imageId, mark }: MarkWrite) {
  if (adminGalleryId) return api.images.update(imageId, mark);
  if (!shareToken) return Promise.reject(new Error("no token"));
  return "rating" in mark
    ? api.public.rateImage(shareToken, imageId, mark.rating, galleryToken)
    : api.public.flagImage(shareToken, imageId, mark.color_flag, galleryToken);
}

/** Sends one mark, however long it takes and whatever is on screen by then. */
export function sendMark(qc: QueryClient, target: MarkTarget, write: MarkWrite, onRefused: (err: unknown) => void) {
  const { adminGalleryId } = target;
  const lists = adminGalleryId
    ? [["gallery-images", adminGalleryId], ["gallery-search", adminGalleryId]]
    : [["public-images"]];

  // Each write gets an observer of its own: `useMutation` hands the options of the latest render to
  // a write that is still waiting.
  const observer = new MutationObserver<ImageResponse, Error, MarkWrite>(qc, {
    mutationKey: MARK_KEY,
    // One queue per photo. Within it the marks arrive in the order they were made, also after a
    // dropped connection held several back: otherwise "green, then red" could end up green. Across
    // photos nobody waits: on a slow line a single queue takes so long that marks get lost with
    // the closed tab, and are missing from a download started right after.
    scope: { id: `image-mark:${write.imageId}` },
    mutationFn: (w) => asOwnImageWrite(w.imageId, () => writeMark(target, w)),
    // Setting a flag twice does no harm, so ride out a hiccup before bothering anyone.
    retry: (failures, err) =>
      isRateLimited(err) ? failures < RATE_LIMIT_RETRIES : failures < RETRIES && isTemporaryError(err),
    retryDelay: (failures, err) => (isRateLimited(err) ? RATE_LIMIT_WAIT_MS : 1000 * 2 ** failures),
    onSuccess: (updated) => {
      for (const queryKey of lists) {
        patchImageInLists(qc, queryKey, updated);
        // A list on its way right now may have been read before this write, and would take it back.
        qc.invalidateQueries({ queryKey, fetchStatus: "fetching" });
      }
    },
    onError: (err) => {
      onRefused(err);
      // Only the answer may have got lost: show what is really stored.
      for (const queryKey of lists) qc.invalidateQueries({ queryKey });
    },
  });
  observer
    .mutate(write)
    .catch(() => {}) // onError has reported it
    .finally(() => observer.reset()); // lets go of the finished write
}

/** What a photo shows: what was just picked for it and is still on its way, else what is stored. */
export function shownMarks(
  img: Pick<ImageResponse, "id" | "color_flag" | "rating"> | undefined,
  pending: MarkWrite[],
): { flag: ColorFlag; rating: number } {
  let flag: ColorFlag = img?.color_flag ?? "none";
  let rating: number = img?.rating ?? 0;
  for (const { imageId, mark } of pending) {
    if (imageId !== img?.id) continue;
    if ("rating" in mark) rating = mark.rating;
    else flag = mark.color_flag;
  }
  return { flag, rating };
}

/** The marks that are not confirmed yet, oldest first — feed them to {@link shownMarks}. */
export function usePendingMarks(): MarkWrite[] {
  return useMutationState({
    filters: { mutationKey: MARK_KEY, status: "pending" },
    select: (m) => m.state.variables as MarkWrite,
  });
}

/**
 * Shared flags and stars, for the grid and the lightbox alike. A pick shows at once (see
 * {@link usePendingMarks}), stays with its photo when the viewer moves on, and vanishes again — with
 * a message — if the server refuses.
 */
export function useImageMarks({ adminGalleryId, shareToken, galleryToken }: MarkTarget) {
  const qc = useQueryClient();
  const errorText = useErrorText();
  const setMark = useCallback(
    (write: MarkWrite) =>
      sendMark(qc, { adminGalleryId, shareToken, galleryToken }, write, (err) => toast.error(errorText(err))),
    [qc, adminGalleryId, shareToken, galleryToken, errorText],
  );
  return { setMark, pending: usePendingMarks() };
}
