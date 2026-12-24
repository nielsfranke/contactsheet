// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { Loader2 } from "lucide-react";
import { useTranslations } from "next-intl";
import { useUnsavedGuard } from "@/hooks/useUnsavedGuard";
import { cn } from "@/lib/utils";
import { useLightboxStore } from "@/store/lightbox";

/**
 * "Still saving, please keep this page open", for as long as {@link useUnsavedGuard} finds something
 * unsaved. Without a connection that can be minutes, in which people want to go on choosing: so it is
 * no toast, but small, lets every tap through, and stays off the lightbox's buttons at the bottom.
 */
export function UnsavedNotice() {
  const t = useTranslations("common");
  const late = useUnsavedGuard();
  const inLightbox = useLightboxStore((s) => s.isOpen);
  return (
    <div
      role="status"
      className={cn(
        "pointer-events-none fixed inset-x-0 z-[60] flex justify-center px-4",
        inLightbox ? "top-24 sm:top-16" : "bottom-4",
      )}
    >
      {late && (
        <span className="inline-flex items-center gap-2 rounded-2xl bg-black/80 px-3 py-1.5 text-xs text-white shadow-lg ring-1 ring-white/20">
          <Loader2 size={14} className="shrink-0 animate-spin" aria-hidden />
          {t("stillSaving")}
        </span>
      )}
    </div>
  );
}
