// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { createContext, useCallback, useContext, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { FLAG_COLORS } from "@/lib/flags";
import type { ColorFlag, FlagLabels } from "@/lib/types";
import { cn } from "@/lib/utils";

const FlagLabelsContext = createContext<FlagLabels | null>(null);

/** Hands the photographer's own flag names (`app_settings.flag_labels`) to everything below. */
export function FlagLabelsProvider({ labels, children }: { labels: FlagLabels | null | undefined; children: ReactNode }) {
  return <FlagLabelsContext.Provider value={labels ?? null}>{children}</FlagLabelsContext.Provider>;
}

/**
 * What a flag is called: the photographer's own name, else the translated built-in one
 * (Select / Reject / Maybe / Favourite). The one source for every tooltip, filter, group and
 * list, for clients and admin alike.
 */
export function useFlagLabel(): (flag: ColorFlag) => string {
  const labels = useContext(FlagLabelsContext);
  const t = useTranslations("gallery");
  return useCallback(
    (flag) => (flag === "none" ? t("flags.none") : labels?.[flag] || t(`lightbox.flagLabels.${flag}`)),
    [labels, t],
  );
}

/** Which color means what. A screen reader also hears the color itself. */
export function FlagLegend({ className, id }: { className?: string; id?: string }) {
  const t = useTranslations("gallery");
  const flagLabel = useFlagLabel();
  return (
    <ul id={id} aria-label={t("flagLegend")} className={cn("flex flex-wrap gap-x-4 gap-y-1.5 text-xs", className)}>
      {FLAG_COLORS.map((f) => (
        <li key={f.value} className="flex min-w-0 items-center gap-1.5">
          <span className={cn("h-2.5 w-2.5 shrink-0 rounded-full", f.bg)} aria-hidden />
          <span className="sr-only">{t(`flags.${f.value}`)}: </span>
          <span className="min-w-0 wrap-anywhere">{flagLabel(f.value)}</span>
        </li>
      ))}
    </ul>
  );
}
