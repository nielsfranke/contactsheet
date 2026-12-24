// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useCallback } from "react";
import { useTranslations } from "next-intl";
import { getErrorCode } from "@/lib/api";

/**
 * What to tell the viewer about a failed request: the backend's stable `code` in their language
 * (`errors.*`), else the server's own English detail, else a plain "something went wrong".
 */
export function useErrorText(): (err: unknown) => string {
  const te = useTranslations("errors");
  return useCallback(
    (err: unknown) => {
      const code = getErrorCode(err);
      if (code && te.has(code)) return te(code);
      return err instanceof Error && err.message ? err.message : te("unknown");
    },
    [te],
  );
}
