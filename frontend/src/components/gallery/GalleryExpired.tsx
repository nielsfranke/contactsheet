// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { Clock } from "lucide-react";
import { useTranslations } from "next-intl";
import { GalleryStatusScreen } from "./GalleryStatusScreen";

export function GalleryExpired() {
  const t = useTranslations("gallery.expired");
  return (
    <GalleryStatusScreen>
      <div className="text-center space-y-4">
        <div className="flex justify-center">
          <Clock size={48} className="text-zinc-600" />
        </div>
        <h1 className="text-xl font-semibold text-zinc-200">{t("title")}</h1>
        <p className="mx-auto max-w-xs text-sm text-zinc-500">{t("body")}</p>
      </div>
    </GalleryStatusScreen>
  );
}
