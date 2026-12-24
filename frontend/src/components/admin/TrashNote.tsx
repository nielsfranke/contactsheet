// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useQuery } from "@tanstack/react-query";
import { useTranslations } from "next-intl";
import { api } from "@/lib/api";

/** Below the question in every delete dialog: nobody can open the photos any more, but the disk
 *  space comes back later (`TRASH_RETENTION_DAYS` on the server). */
export function TrashNote() {
  const t = useTranslations("admin.shell");
  const { data: settings } = useQuery({
    queryKey: ["admin-settings"],
    queryFn: () => api.adminSettings.get(),
  });
  if (!settings) return null;
  return <p className="text-xs text-muted-foreground">{t("trashNote", { days: settings.trash_retention_days })}</p>;
}
