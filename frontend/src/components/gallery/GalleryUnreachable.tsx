// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { CloudOff } from "lucide-react";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { GalleryStatusScreen } from "./GalleryStatusScreen";

/** No connection, or the server is just not answering. Says nothing about the link, because we don't
 *  know anything about it — unlike the "not available" screen, which sends the client to ask for a
 *  new one. */
export function GalleryUnreachable({ onRetry }: { onRetry: () => void }) {
  const t = useTranslations("gallery.unreachable");
  return (
    <GalleryStatusScreen>
      <div className="text-center space-y-4" role="alert">
        <div className="flex justify-center">
          <CloudOff size={48} className="text-zinc-600" />
        </div>
        <h1 className="text-xl font-semibold text-zinc-200">{t("title")}</h1>
        <p className="mx-auto max-w-xs text-sm text-zinc-500">{t("body")}</p>
        <Button onClick={onRetry} variant="secondary">
          {t("retry")}
        </Button>
      </div>
    </GalleryStatusScreen>
  );
}
