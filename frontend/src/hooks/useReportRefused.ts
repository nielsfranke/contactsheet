// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useCallback } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";
import { refusedByReason, type RefusedFile } from "@/lib/upload-refused";

/** Tell the uploader which files were left out, and why. */
export function useReportRefused(): (refused: RefusedFile[]) => void {
  const te = useTranslations("errors");
  return useCallback(
    (refused: RefusedFile[]) => {
      for (const { code, count, names } of refusedByReason(refused)) {
        const reason = te.has(code) ? te(code) : "";
        // Names to read and maybe write down: longer than the usual four seconds.
        toast.error(te("files_not_uploaded", { count, names, reason }), { duration: 12_000 });
      }
    },
    [te],
  );
}
