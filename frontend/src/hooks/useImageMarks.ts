// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import {
  useMutation,
  useMutationState,
  useQueryClient,
  type MutationObserverOptions,
  type QueryClient,
} from "@tanstack/react-query";
import { toast } from "sonner";
import { api, isTemporaryError } from "@/lib/api";
import { patchImageInLists } from "@/lib/image-cache";
import { markOwnImageWrite } from "@/lib/realtime-refetch-guard";
import type { ColorFlag, ImageResponse, Rating } from "@/lib/types";
import { useErrorText } from "./useErrorText";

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

const MARK_KEY = ["image-mark"];
const RETRIES = 3;

function writeMark({ adminGalleryId, shareToken, galleryToken }: MarkTarget, { imageId, mark }: MarkWrite) {
  if (adminGalleryId) return api.images.update(imageId, mark);
  if (!shareToken) return Promise.reject(new Error("no token"));
  return "rating" in mark
    ? api.public.rateImage(shareToken, imageId, mark.rating, galleryToken)
    : api.public.flagImage(shareToken, imageId, mark.color_flag, galleryToken);
}

/** The mutation behind {@link useImageMarks}, apart from React so it can be tested. */
export function imageMarkMutation(
  qc: QueryClient,
  target: MarkTarget,
  onRefused: (err: unknown) => void,
): MutationObserverOptions<ImageResponse, Error, MarkWrite> {
  return {
    mutationKey: MARK_KEY,
    // One at a time, in the order they were made — also after a dropped connection held several
    // back. Otherwise "green, then red" on one photo could arrive as "red, then green".
    scope: { id: "image-marks" },
    mutationFn: (write) => writeMark(target, write),
    // Setting a flag twice does no harm, so ride out a hiccup before bothering anyone.
    retry: (failures, err) => failures < RETRIES && isTemporaryError(err),
    retryDelay: (failures, err) =>
      (err as { status?: number }).status === 429 ? 20_000 : 1000 * 2 ** failures,
    onMutate: ({ imageId }) => markOwnImageWrite(imageId),
    onSuccess: (updated, { imageId }) => {
      markOwnImageWrite(imageId); // the live echo comes now, which can be long after the click
      patchImageInLists(qc, target.adminGalleryId ? ["gallery-images", target.adminGalleryId] : ["public-images"], updated);
      if (target.adminGalleryId) patchImageInLists(qc, ["gallery-search", target.adminGalleryId], updated);
    },
    onError: onRefused,
  };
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

/**
 * Shared flags and stars, for the grid and the lightbox alike. `pending` are the picks that are not
 * confirmed yet (feed them to {@link shownMarks}): they show at once, stay with their photo when the
 * viewer moves on, and vanish again — with a message — if the server refuses.
 */
export function useImageMarks(target: MarkTarget) {
  const qc = useQueryClient();
  const errorText = useErrorText();
  const { mutate } = useMutation(imageMarkMutation(qc, target, (err) => toast.error(errorText(err))));
  const pending = useMutationState({
    filters: { mutationKey: MARK_KEY, status: "pending" },
    select: (m) => m.state.variables as MarkWrite,
  });
  return { setMark: mutate, pending };
}
