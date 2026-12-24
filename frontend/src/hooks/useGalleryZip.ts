// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { pollJob } from "@/lib/poll-job";
import type { ZipJob } from "@/lib/types";
import { useErrorText } from "./useErrorText";

function triggerBrowserDownload(url: string) {
  const a = document.createElement("a");
  a.href = url;
  a.rel = "noopener";
  // A download, not a way out of the page: otherwise the browser asks "leave this page?" while marks
  // are still being saved (useUnsavedGuard). The file name comes from the server.
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/** Drops when the owning page unmounts, so nothing keeps running (or downloads) for a page the user
 *  already left. */
function useAlive() {
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  return alive;
}

/** Public client gallery: ZIP via the streaming endpoint — one GET the browser downloads directly,
 *  no job/poll and no "preparing" wait. The browser's own download UI shows progress + ETA (the
 *  response carries a real Content-Length). Mirrors the {start, startImages, preparing, error}
 *  interface of the job-based builder; start/startImages also resolve to the error (or null), for
 *  callers without a place that shows `error`. */
export function useGalleryZip(shareToken: string, galleryToken?: string) {
  const [preparing, setPreparing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const errorText = useErrorText();
  const alive = useAlive();

  async function go(sel: { subs?: string[]; images?: string[] }, onSuccess?: () => void): Promise<string | null> {
    setError(null);
    setPreparing(true);
    // A plain navigation can't recover from a non-2xx: the tab would show the JSON error instead
    // of the gallery (a 12 h token expired in a long-open tab, downloads switched off meanwhile).
    // Preparing the selection runs the same gates first and keeps the failure in the page.
    let selection: string;
    try {
      ({ selection } = await api.public.zipPrepare(shareToken, sel, galleryToken));
    } catch (e) {
      if (!alive.current) return null;
      const message = errorText(e);
      setError(message);
      setPreparing(false);
      return message;
    }
    if (!alive.current) return null;
    triggerBrowserDownload(api.public.zipStreamUrl(shareToken, selection, galleryToken));
    // The browser's download manager owns it from here; clear the transient button state.
    setTimeout(() => {
      if (alive.current) setPreparing(false);
    }, 1200);
    onSuccess?.();
    return null;
  }

  function start(subIds: string[], onSuccess?: () => void) {
    return go({ subs: subIds }, onSuccess);
  }
  function startImages(imageIds: string[], onSuccess?: () => void) {
    return go({ images: imageIds }, onSuccess);
  }

  return { start, startImages, preparing, error, setError };
}

/** Admin gallery: create a ZIP job (whole gallery + sub-galleries, or a filtered selection), wait until
 *  it is built, then trigger the browser download. Same interface as the public variant. */
export function useAdminGalleryZip(galleryId: string) {
  const [preparing, setPreparing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const errorText = useErrorText();
  const alive = useAlive();

  async function run(create: () => Promise<ZipJob>, onSuccess?: () => void): Promise<string | null> {
    setError(null);
    setPreparing(true);
    let failed: string | null = null;
    try {
      const { id } = await create();
      const job = await pollJob(() => api.galleries.getZip(galleryId, id), alive);
      if (job?.status === "ready") {
        triggerBrowserDownload(api.galleries.zipDownloadUrl(galleryId, id));
        onSuccess?.();
      } else if (job) {
        failed = errorText(new Error(job.error_message ?? ""));
      }
    } catch (e) {
      failed = errorText(e);
    }
    if (!alive.current) return null;
    setError(failed);
    setPreparing(false);
    return failed;
  }

  function start(subIds: string[], onSuccess?: () => void) {
    return run(() => api.galleries.createMultiZip(galleryId, subIds), onSuccess);
  }
  function startImages(imageIds: string[], onSuccess?: () => void) {
    return run(() => api.galleries.createFilteredZip(galleryId, imageIds), onSuccess);
  }

  return { start, startImages, preparing, error, setError };
}
