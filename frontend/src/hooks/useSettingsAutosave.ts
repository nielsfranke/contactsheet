// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useEffect, useRef, useState } from "react";
import { useIsMutating, useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { AppSettings, AppSettingsUpdate } from "@/lib/types";
import { useAskBeforeClose } from "@/hooks/useUnsavedGuard";
import { useFlagNameEdits } from "@/store/flag-name-edits";

export type AutosaveStatus = "idle" | "saving" | "saved" | "error";

const SETTINGS_KEY = ["admin-settings"];
const MUTATION_KEY = ["admin-settings-autosave"];

// The settings as the server last confirmed them, and what failed in the current run of saves: with
// several waiting, the cache holds values none of them may ever get stored. Shared by all settings
// pages, because a save goes on when the photographer moves to the next one.
let confirmed: AppSettings | undefined;
const failedKeys = new Set<string>();

/** For the admin shell: closing the page asks while settings are not stored yet, on any admin page. */
export function useUnsavedSettingsGuard() {
  const saving = useIsMutating({ mutationKey: MUTATION_KEY }) > 0;
  const openNames = useFlagNameEdits((s) => Object.keys(s.edits).length > 0);
  useAskBeforeClose(saving || openNames);
}

/**
 * Auto-save for the admin settings pages — no Save button. `save(patch)` PATCHes a partial
 * `AppSettingsUpdate`, optimistically merges it into the `["admin-settings"]` cache (so toggles &
 * dropdowns flip instantly with no refetch flash), then reconciles with the server response.
 * `status` drives a small "Saving…/Saved" indicator; it auto-returns to idle ~2s after a save.
 * With several saves waiting it speaks for all of them: "Saved" only once the last one is through and
 * nothing that failed on the way is still missing. Until then, closing the page asks first
 * (`useUnsavedSettingsGuard`).
 *
 * Callers wire discrete controls (toggles/selects) to fire `save` immediately and text fields to
 * fire on blur (only when the value actually changed and is valid). `save` tells whether the server
 * took it, for a field that keeps what was typed when it didn't.
 */
export function useSettingsAutosave() {
  const qc = useQueryClient();
  const [status, setStatus] = useState<AutosaveStatus>("idle");
  const idleTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const isLast = () => qc.isMutating({ mutationKey: MUTATION_KEY }) <= 1;

  const settle = () => {
    // Reconcile with the server's state (e.g. masked notification secrets), but only after the last
    // save, so an earlier answer can't revert a later toggle.
    if (!isLast()) return;
    if (confirmed) qc.setQueryData(SETTINGS_KEY, confirmed);
    if (failedKeys.size > 0) {
      setStatus("error");
      return;
    }
    setStatus("saved");
    idleTimer.current = setTimeout(() => setStatus("idle"), 2000);
  };

  const mutation = useMutation({
    mutationKey: MUTATION_KEY,
    // One PATCH at a time, in call order — see useGallerySettingsAutosave (out-of-order commits
    // could persist an older value than the one the UI shows as saved).
    scope: { id: "admin-settings-autosave" },
    mutationFn: (patch: AppSettingsUpdate) => api.adminSettings.update(patch),
    onMutate: async (patch) => {
      setStatus("saving");
      if (idleTimer.current) clearTimeout(idleTimer.current);
      await qc.cancelQueries({ queryKey: SETTINGS_KEY });
      const prev = qc.getQueryData<AppSettings>(SETTINGS_KEY);
      if (prev) qc.setQueryData<AppSettings>(SETTINGS_KEY, { ...prev, ...patch } as AppSettings);
    },
    onError: (_err, patch) => {
      Object.keys(patch).forEach((key) => failedKeys.add(key));
      settle();
    },
    onSuccess: (data, patch) => {
      confirmed = data;
      Object.keys(patch).forEach((key) => failedKeys.delete(key));
      settle();
    },
  });
  useEffect(() => () => { if (idleTimer.current) clearTimeout(idleTimer.current); }, []);

  return {
    save: (patch: AppSettingsUpdate): Promise<boolean> => {
      if (qc.isMutating({ mutationKey: MUTATION_KEY }) === 0) {
        confirmed = qc.getQueryData<AppSettings>(SETTINGS_KEY);
        failedKeys.clear();
      }
      return mutation.mutateAsync(patch).then(() => true, () => false);
    },
    status,
  };
}
