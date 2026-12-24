// SPDX-FileCopyrightText: 2026 Niels Franke
// SPDX-License-Identifier: AGPL-3.0-or-later

"use client";

import { useCallback, useEffect, useRef } from "react";
import { useTranslations } from "next-intl";
import { toast } from "sonner";
import { useErrorText } from "./useErrorText";

const PREVIEW_CHARS = 120;

/**
 * Sends something the viewer wrote, for the form that holds it (so call the hook there). Resolves to
 * whether the server took it, and says so if not. Then the form still has the text, unless the viewer
 * has moved on to another photo and it is gone: in that case the message keeps the text and offers to
 * send it again.
 */
export function useSendDraft() {
  const t = useTranslations("errors");
  const errorText = useErrorText();
  const formIsOpen = useRef(false);
  useEffect(() => {
    formIsOpen.current = true;
    return () => {
      formIsOpen.current = false;
    };
  }, []);

  return useCallback(
    async function send(text: string, write: () => Promise<unknown>): Promise<boolean> {
      try {
        await write();
        return true;
      } catch (err) {
        if (formIsOpen.current) {
          toast.error(errorText(err));
        } else {
          toast.error(errorText(err), {
            description: text.length > PREVIEW_CHARS ? `${text.slice(0, PREVIEW_CHARS)}…` : text,
            duration: Infinity,
            closeButton: true,
            action: { label: t("sendAgain"), onClick: () => void send(text, write) },
          });
        }
        return false;
      }
    },
    [errorText, t],
  );
}
